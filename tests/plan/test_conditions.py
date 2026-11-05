"""The condition grammar (docs/contracts/M1.md section 2.6): goldens, the reference parser, every shipped condition, properties.

contracts/golden/conditions.v1.json was written by hand from the grammar and the semantics, not by the code; a failure
here is a bug in the code or a contract question, never a reason to edit the fixture."""
from __future__ import annotations

import importlib.util
import json
import math
import re

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from ds_agents.plan import conditions
from ds_agents.plan.canonical import plan_digest, step_key
from ds_agents.plan.conditions import (
    CHECK_ROOTS,
    MAX_NESTING,
    ROOTS,
    ConditionSyntaxError,
    evaluate,
    parse,
    paths,
    render,
    validate_roots,
)
from ds_agents.plan.ir import Cond, CondBool, CondCmp, CondConst, CondIn, CondNot, CondPath, CondRange, PlanRevision

from .golden import ROOT, load

G = load("conditions.v1.json")
ADAPTER = TypeAdapter(Cond)
KEYWORDS = ("and", "or", "not", "in", "exists", "is", "null", "true", "false")


def ast_of(cond) -> dict:
    return cond.model_dump(mode="json")


def same(a, b) -> bool:
    """Equal as JSON text, so 1 and 1.0 and True are told apart."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def build(ast: dict):
    return ADAPTER.validate_python(ast)


def assert_round_trip(cond) -> None:
    """`parse(render(cond))` is `cond` and rendering it again gives the same text. Compared by JSON form: pydantic's `==` says
    `CondCmp(value=1.0) == CondCmp(value=True)` (and 0.0 == -0.0), so `==` alone would pass a renderer that confuses them."""
    text = render(cond)
    assert same(ast_of(parse(text)), ast_of(cond))
    assert render(parse(text)) == text


# --- the reference parser, read-only, loaded by file path ---------------------------------------------------------------------

def _load_reference():
    spec = importlib.util.spec_from_file_location("reference_condition", ROOT / "skills" / "_shared" / "condition.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REF = _load_reference()


def from_reference(node: dict) -> dict:
    """The one mapping of the contract: a range bound of +-inf becomes None and its inclusive flag False."""
    out = dict(node)
    if "args" in node:
        out["args"] = [from_reference(a) for a in node["args"]]
    if "arg" in node:
        out["arg"] = from_reference(node["arg"])
    if node["op"] in ("in_range", "not_in_range"):
        for side in ("lo", "hi"):
            if math.isinf(node[side]):
                out[side], out[f"{side}_inc"] = None, False
    return out


def to_reference(node: dict) -> dict:
    """The inverse, for evaluating our ASTs with the reference evaluator."""
    out = dict(node)
    if "args" in node:
        out["args"] = [to_reference(a) for a in node["args"]]
    if "arg" in node:
        out["arg"] = to_reference(node["arg"])
    if node["op"] in ("in_range", "not_in_range"):
        out["lo"] = -math.inf if node["lo"] is None else node["lo"]
        out["hi"] = math.inf if node["hi"] is None else node["hi"]
    return out


def reference_parse(text: str):
    try:
        return REF.parse(text)
    except REF.ParseError:
        return None


# --- roots ---------------------------------------------------------------------------------------------------------------------

def test_roots_are_the_references_plus_steps_and_inputs():
    assert ROOTS == ("profile", "params", "goal", "prefs", "data", "design", "task", "workload", "deploy", "ops", "run", "steps",
                     "inputs")
    assert ROOTS[:11] == REF.ROOTS and ROOTS[11:] == ("steps", "inputs")
    assert CHECK_ROOTS == ROOTS + ("artifact", "args")


def test_the_module_exports_the_models_it_documents():
    for name in ("Cond", "CondBool", "CondNot", "CondCmp", "CondIn", "CondRange", "CondPath", "CondConst", "CondLiteral",
                 "FiniteFloat"):
        assert hasattr(conditions, name), name


# --- parse goldens -------------------------------------------------------------------------------------------------------------

def test_the_fixture_has_accepted_and_rejected_texts():
    assert len(G["parse"]) > 100 and G["render"] and G["evaluate"]
    assert any("ast" in c for c in G["parse"]) and any("error" in c for c in G["parse"])


@pytest.mark.parametrize("case", [c for c in G["parse"] if "ast" in c], ids=lambda c: repr(c["text"])[:70])
def test_parse_golden_ast(case):
    cond = parse(case["text"])
    assert same(ast_of(cond), case["ast"])
    assert cond == build(case["ast"])


@pytest.mark.parametrize("case", [c for c in G["parse"] if "error" in c], ids=lambda c: repr(c["text"])[:70])
def test_parse_golden_error_position(case):
    with pytest.raises(ConditionSyntaxError) as raised:
        parse(case["text"])
    assert raised.value.position == case["error"]["position"]
    assert isinstance(raised.value, ValueError) and str(raised.value)


@pytest.mark.parametrize("text, position", [
    ("a in [inf, inf]", 5), ("a in (inf, inf)", 5), ("a in [-inf, -inf]", 5), ("a in (-inf, -inf]", 5), ("a not in [inf, 5]", 9),
    ("a in [0, -inf)", 5), ("b exists and a in [2, 1)", 18),
])
def test_an_empty_range_is_a_syntax_error_at_its_opening_bracket(text, position):
    with pytest.raises(ConditionSyntaxError) as raised:
        parse(text)
    assert raised.value.position == position


@pytest.mark.parametrize("text, position", [
    ("a in [0, infinity)", 9), ("a in [0, x)", 9), ("a in [0, $inf)", 9), ("a in [Inf, 3]", 6), ("a in [+inf, 3]", 6),
    ("a in [0, inf.x)", 9), ("a in [-infinity, 3]", 6), ("a in [0, 'inf')", 9), ("a in [0, true)", 9),
])
def test_a_range_bound_is_a_number_or_inf(text, position):
    with pytest.raises(ConditionSyntaxError) as raised:
        parse(text)
    assert raised.value.position == position


@pytest.mark.parametrize("text, position", [("a == '\ud800'", 6), ("\udfff exists", 0)])
def test_a_lone_surrogate_is_a_syntax_error_at_its_offset(text, position):
    with pytest.raises(ConditionSyntaxError) as raised:
        parse(text)
    assert raised.value.position == position


def test_a_dollar_prefix_is_dropped_from_the_path():
    assert parse("$a.b == 1") == parse("a.b == 1")
    assert paths(parse("$a == 1 and $a.b exists")) == ("a", "a.b")


def test_a_dotted_path_with_a_keyword_segment_is_a_path_and_a_lone_keyword_is_not():
    for word in KEYWORDS:
        assert parse(f"x.{word} exists") == CondPath(op="exists", path=f"x.{word}")
        assert parse(f"{word}.x exists") == CondPath(op="exists", path=f"{word}.x")
        with pytest.raises(ConditionSyntaxError):
            parse(f"{word} == 1")


def test_inf_is_not_a_keyword_a_path_may_be_named_inf():
    assert parse("inf in [-inf, inf]") == CondRange(op="in_range", path="inf", lo=None, hi=None, lo_inc=False, hi_inc=False)


def test_whitespace_is_ascii_and_a_number_is_ascii():
    for text, position in (("a\u00a0== 1", 1), ("a == \u0663", 5), ("\u00e9 == 1", 0), ("a == '\u0663' and \u0663", 13)):
        with pytest.raises(ConditionSyntaxError) as raised:
            parse(text)
        assert raised.value.position == position, text
    assert parse("a\f==\v1\r") == parse("a == 1")


def test_a_very_deep_nesting_is_a_syntax_error_not_a_recursion_error():
    for text in ("(" * 100_000 + "a exists" + ")" * 100_000, "not " * 100_000 + "a exists"):
        with pytest.raises(ConditionSyntaxError) as raised:
            parse(text)
        assert 0 <= raised.value.position <= len(text)


def test_a_moderate_nesting_parses():
    cond = parse("(" * MAX_NESTING + "a exists" + ")" * MAX_NESTING)
    assert cond == CondPath(op="exists", path="a")
    deep = parse("not " * MAX_NESTING + "a exists")
    assert render(deep) == "not " * MAX_NESTING + "a exists"


# --- the nesting cap: a condition that parses must be one the plan can hash, key and store --------------------------------------

PLAN = load("digests.v1.json")["plan"]
OPENER = re.compile(r"\bnot\b|\(")


def nested_not(n: int) -> str:
    return "not " * n + "a exists"


def nested_parens(n: int) -> str:
    return "(" * n + "a exists" + ")" * n


def nested_bool(n: int) -> str:
    """n parenthesised groups, each an and/or of a leaf and the group inside: n nested CondBool, the shape that costs pydantic's
    JSON writer two levels per step."""
    text = "a exists"
    for d in range(1, n + 1):
        text = f"b{d} exists {'and' if d % 2 else 'or'} ({text})"
    return text


def nested_mixed(n: int) -> str:
    """`not (b or <inner>)` n // 2 times: n levels of `not` and parentheses, a CondNot and a CondBool for every two."""
    text = "a exists"
    for d in range(1, n // 2 + 1):
        text = f"not (b{d} exists {'or' if d % 2 else 'and'} {text})"
    return text


SHAPES = {"not": nested_not, "parentheses": nested_parens, "and_or": nested_bool, "not_and_parentheses": nested_mixed}


@pytest.mark.parametrize("shape", SHAPES)
def test_a_condition_nested_past_the_cap_is_a_syntax_error_at_the_opener_that_exceeds_it(shape):
    text = SHAPES[shape](MAX_NESTING + 2)
    too_deep = [m.start() for m in OPENER.finditer(text)][MAX_NESTING]       # the `not` or `(` that nests one level too many
    with pytest.raises(ConditionSyntaxError, match="nested") as raised:
        parse(text)
    assert raised.value.position == too_deep


@pytest.mark.parametrize("shape", SHAPES)
def test_a_condition_nested_to_the_cap_parses_and_the_plan_holding_it_digests_keys_and_dumps(shape):
    """pydantic's serialiser gives up at 98 nested `not`, at 49 nested and/or on its JSON writer (two levels each) and at 33
    pairs of both; before the cap such a condition parsed, went into a Step, and then made plan_digest, step_key and
    model_dump_json raise 'Circular reference detected (depth exceeded)'."""
    cond = parse(SHAPES[shape](MAX_NESTING))
    assert_round_trip(cond)
    steps = [dict(s) for s in PLAN["steps"]]
    steps[2]["when"] = cond
    plan = PlanRevision.model_validate({**PLAN, "steps": steps})
    plan_digest(plan)
    step_key(plan=plan, step_id=plan.steps[2].id, inputs={}, image=None)
    again = PlanRevision.model_validate_json(plan.model_dump_json())
    assert again == plan and plan_digest(again) == plan_digest(plan)


def test_the_cap_counts_the_levels_open_at_once_not_the_groups_in_all():
    many_groups = parse(" and ".join(f"(a{i} exists or b{i} exists)" for i in range(200)))
    assert len(many_groups.args) == 200
    many_nots = parse(" or ".join(f"not a{i} exists" for i in range(200)))
    assert len(many_nots.args) == 200
    assert len(parse(" and ".join(f"not (a{i} exists or not b{i} exists)" for i in range(200))).args) == 200
    both = parse("(" + nested_not(MAX_NESTING - 1) + ") and (" + nested_not(MAX_NESTING - 1) + ")")
    assert len(both.args) == 2


def test_the_cap_is_met_before_the_end_of_the_text_is():
    with pytest.raises(ConditionSyntaxError, match="nested") as raised:
        parse("(" * (MAX_NESTING + 8))                                                    # never closed, and also too deep
    assert raised.value.position == MAX_NESTING


@settings(deadline=None)
@given(st.text(max_size=30))
def test_parse_of_any_text_returns_a_cond_or_raises_the_syntax_error(text):
    try:
        cond = parse(text)
    except ConditionSyntaxError as error:
        assert 0 <= error.position <= len(text)
    else:
        assert_round_trip(cond)


@settings(deadline=None)
@given(st.text(alphabet="ab1.5'\"(){}[], =!<>-$ \nxinfotuls", max_size=24))
def test_parse_of_grammar_like_text_returns_a_cond_or_raises_the_syntax_error(text):
    try:
        cond = parse(text)
    except ConditionSyntaxError as error:
        assert 0 <= error.position <= len(text)
    else:
        assert_round_trip(cond)


# --- render goldens ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", G["render"], ids=lambda c: c["text"][:70])
def test_render_golden(case):
    cond = build(case["ast"])
    assert render(cond) == case["text"]
    assert parse(case["text"]) == cond


@pytest.mark.parametrize("case", [c for c in G["parse"] if "ast" in c], ids=lambda c: repr(c["text"])[:70])
def test_render_of_a_parsed_golden_parses_back_to_it_and_is_stable(case):
    assert_round_trip(build(case["ast"]))


@pytest.mark.parametrize("x, text", [
    (1.0, "1.0"), (0.5, "0.5"), (-2.5, "-2.5"), (0.0, "0.0"), (-0.0, "-0.0"), (1e-7, "0.0000001"),
    (1e22, "10000000000000000000000"),
    (5e-324, "0." + "0" * 323 + "5"), (123456789.125, "123456789.125"), (1e16, "10000000000000000"),
])
def test_render_numbers_are_plain_decimals(x, text):
    assert render(CondCmp(op="==", path="a", value=x)) == f"a == {text}"
    assert parse(f"a == {text}") == CondCmp(op="==", path="a", value=x)


def test_render_strings_are_single_quoted_unless_they_contain_a_single_quote():
    assert render(CondCmp(op="==", path="a", value="x")) == "a == 'x'"
    assert render(CondCmp(op="==", path="a", value="it's")) == 'a == "it\'s"'
    assert render(CondCmp(op="==", path="a", value='say "hi"')) == "a == 'say \"hi\"'"
    assert render(CondCmp(op="==", path="a", value="line\nbreak")) == "a == 'line\nbreak'"
    assert parse(render(CondCmp(op="==", path="a", value="line\nbreak"))) == CondCmp(op="==", path="a", value="line\nbreak")


# --- evaluate goldens ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", G["evaluate"], ids=lambda c: c["name"])
def test_evaluate_golden(case):
    assert evaluate(build(case["ast"]), case["inputs"]) is case["result"]


@pytest.mark.parametrize("case", [c for c in G["evaluate"] if "const" not in json.dumps(c["ast"])], ids=lambda c: c["name"])
def test_the_golden_evaluate_results_are_the_references(case):
    assert REF.evaluate(to_reference(case["ast"]), case["inputs"]) is case["result"]


def test_evaluate_covers_each_missing_path_rule():
    names = {c["name"] for c in G["evaluate"]}
    for needle in ("== missing path", "!= missing path", "< missing path", "in missing path", "not in missing path",
                   "range missing path", "not in range missing path", "exists missing", "is null missing", "is not null missing"):
        assert any(n.startswith(needle) for n in names), needle


def test_evaluate_inputs_may_be_any_mapping_and_hold_tuples():
    from types import MappingProxyType

    inputs = MappingProxyType({"a": MappingProxyType({"b": (1, 2)}), "n": 7})
    assert evaluate(parse("a.b exists and n > 6"), inputs) is True
    assert evaluate(parse("a.b.c exists"), inputs) is False


def test_evaluate_is_total_on_odd_numbers():
    big = 10**400
    assert evaluate(parse("a < 5"), {"a": -big}) is True and evaluate(parse("a < 5"), {"a": big}) is False
    assert evaluate(parse("a > 1000"), {"a": big}) is True
    assert evaluate(parse("a == 5"), {"a": big}) is False and evaluate(parse("a != 5"), {"a": big}) is True
    assert evaluate(parse("a in [0, 10]"), {"a": big}) is False
    nan = float("nan")
    assert evaluate(parse("a == 1"), {"a": nan}) is False and evaluate(parse("a != 1"), {"a": nan}) is True
    assert evaluate(parse("a < 1"), {"a": nan}) is False and evaluate(parse("a in [0, 1]"), {"a": nan}) is False
    assert evaluate(parse("a not in [0, 1]"), {"a": nan}) is False
    assert evaluate(parse("a exists and a is not null"), {"a": nan}) is True
    assert evaluate(parse("a in (-inf, inf)"), {"a": float("inf")}) is False        # an open interval holds no infinity
    assert evaluate(parse("a in (-inf, inf)"), {"a": 1e308}) is True


def test_evaluate_equality_tolerance_is_one_in_a_billion():
    assert evaluate(parse("a == 1000000"), {"a": 1000000.0009}) is True        # rel_tol 1e-9
    assert evaluate(parse("a == 1000000"), {"a": 1000000.002}) is False
    assert evaluate(parse("a == 0"), {"a": 5e-10}) is True                      # abs_tol 1e-9
    assert evaluate(parse("a == 0"), {"a": 5e-9}) is False


# --- the reference parser: cross-check -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", G["parse"], ids=lambda c: repr(c["text"])[:70])
def test_reference_cross_check(case):
    ref = reference_parse(case["text"])
    claim = case["reference"]
    assert claim in ("same", "rejects", "accepts")
    if claim == "same" and "ast" in case:
        assert ref is not None and same(from_reference(ref), case["ast"])
        assert same(from_reference(ref), ast_of(parse(case["text"])))
        assert list(paths(parse(case["text"]))) == REF.paths(ref)
        assert list(validate_roots(parse(case["text"]), REF.ROOTS)) == REF.validate_roots(ref)
    elif claim == "same":
        assert ref is None
    elif claim == "rejects":
        assert ref is None and "ast" in case and case["reason"]
    else:
        assert ref is not None and "error" in case and case["reason"]


def test_every_text_only_one_grammar_accepts_says_why():
    for case in G["parse"]:
        if case["reference"] != "same":
            assert case["reason"].strip(), case["text"]
        else:
            assert "reason" not in case


@pytest.mark.parametrize("text, position", [
    ("a == 5.and b exists", 6), ("a == 5.or b exists", 6), ("a == -5.and b exists", 7), ("a == 5.x", 6), ("a == 5._x", 6),
    ("a in [5.x, 6]", 7), ("a in {1, 5.and}", 10), ("a == 5.", 6),
])
def test_a_number_needs_digits_after_its_dot_whatever_follows_the_dot(text, position):
    """`5.` is not a number (section 2.6: ".5" yes, "5." no). `\\d+\\.\\d*` followed by `\\b` read it as one whenever a word
    character came next (`a == 5.and b exists` parsed as `a == 5.0 and b exists`); the reference tokenizer has the same quirk."""
    with pytest.raises(ConditionSyntaxError) as raised:
        parse(text)
    assert raised.value.position == position


def test_numbers_with_digits_on_both_sides_of_the_dot_still_parse_before_a_word():
    assert parse("a == 5.5 and b exists") == parse("a == 5.50  and b exists")
    assert parse("a == .5 or b exists") == parse("a == 0.5 or b exists")
    assert parse("a == 5 and b exists") == parse("a == 5.0 and b exists")


# --- every shipped condition ---------------------------------------------------------------------------------------------------

CONDITION_KEYS = ("when", "required_if", "confirmatory_when", "skip_when", "applies_when")


def _collect(node, found: set[str], where: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in CONDITION_KEYS:
                assert isinstance(value, str), f"{where}: {key} is {value!r}, not a quoted string"
                found.add(value)
            _collect(value, found, f"{where}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _collect(value, found, f"{where}[{i}]")


def _front_matter(path) -> object:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text.startswith("---\n"), path
    return yaml.safe_load(text[4:text.index("\n---", 4)])


def shipped_conditions() -> set[str]:
    found: set[str] = set()
    for path in sorted((ROOT / "cookbooks").rglob("*.md")):
        _collect(_front_matter(path), found, path.as_posix())
    for path in sorted((ROOT / "skills").rglob("*.yaml")):
        _collect(yaml.safe_load(path.read_text(encoding="utf-8")), found, path.as_posix())
    for path in sorted((ROOT / "skills").rglob("SKILL.md")):
        _collect(_front_matter(path), found, path.as_posix())
    return found


SHIPPED = shipped_conditions()


def test_the_scan_finds_the_conditions_the_cookbooks_and_skill_packs_carry():
    assert SHIPPED, "no shipped condition found: the scan is broken"


def test_the_scan_reads_every_key_the_grammar_is_used_by():
    """COOKBOOKS 3.2: "Used by `when`, `required_if`, `confirmatory_when`, `skip_when` and skill `applies_when`". A pack that
    adds `applies_when` to its SKILL.md front matter must not ship a condition that no fixture case and no test covers."""
    found: set[str] = set()
    front_matter = {"steps": [{"when": "a exists"}], "params": {"x": {"required_if": "b exists"}},
                    "step": {"confirmatory_when": "c exists"}, "checks": [{"skip_when": "d exists"}], "applies_when": "e exists"}
    _collect(front_matter, found, "t")
    assert found == {"a exists", "b exists", "c exists", "d exists", "e exists"}
    with pytest.raises(AssertionError, match="not a quoted string"):                          # a bare YAML `applies_when: true`
        _collect({"applies_when": True}, set(), "t")


@pytest.mark.parametrize("text", sorted(SHIPPED))
def test_every_shipped_condition_parses_renders_and_reads_known_roots(text):
    cond = parse(text)
    assert_round_trip(cond)
    assert validate_roots(cond, CHECK_ROOTS) == ()


def test_the_shipped_skill_conditions_need_check_roots_and_the_cookbook_ones_do_not():
    cond = parse("$artifact.split_spec.time_column is null")
    assert validate_roots(cond) == ("artifact.split_spec.time_column",)
    assert validate_roots(cond, CHECK_ROOTS) == ()
    assert validate_roots(parse("$args.label_time_column is null")) == ("args.label_time_column",)
    assert validate_roots(parse("$steps.select.db_choice.tie == true")) == ()
    assert validate_roots(parse("inputs.x exists and params.y exists and foo.z exists and a exists")) == ("foo.z", "a")


# --- paths and validate_roots --------------------------------------------------------------------------------------------------

def test_paths_are_in_order_of_first_appearance_and_unique():
    cond = parse("b == 1 and (a exists or not b is null) and c.d in {1} and a is null and true")
    assert paths(cond) == ("b", "a", "c.d")
    assert paths(parse("true")) == ()
    assert isinstance(paths(cond), tuple)


def test_validate_roots_returns_the_paths_with_an_unknown_root_in_order():
    cond = parse("x.a == 1 or params.b == 2 or y exists or x.a is null or steps.s.o.k == true")
    assert validate_roots(cond) == ("x.a", "y")
    assert validate_roots(cond, ("x", "y", "params", "steps")) == ()
    assert validate_roots(cond, ()) == paths(cond)
    assert validate_roots(parse("true")) == ()


# --- the AST models ------------------------------------------------------------------------------------------------------------

LEAF = {"op": "exists", "path": "a"}
BAD_ASTS = {
    "and with one arg": {"op": "and", "args": [LEAF]},
    "or with no args": {"op": "or", "args": []},
    "in with no values": {"op": "in", "path": "a", "values": []},
    "not_in with no values": {"op": "not_in", "path": "a", "values": []},
    "empty range (lo above hi)": {"op": "in_range", "path": "a", "lo": 2.0, "hi": 1.0, "lo_inc": True, "hi_inc": True},
    "unbounded lo with lo_inc": {"op": "in_range", "path": "a", "lo": None, "hi": 1.0, "lo_inc": True, "hi_inc": False},
    "unbounded hi with hi_inc": {"op": "not_in_range", "path": "a", "lo": 1.0, "hi": None, "lo_inc": True, "hi_inc": True},
    "infinite bound": {"op": "in_range", "path": "a", "lo": 1.0, "hi": float("inf"), "lo_inc": True, "hi_inc": False},
    "nan bound": {"op": "in_range", "path": "a", "lo": float("nan"), "hi": 1.0, "lo_inc": True, "hi_inc": False},
    "range without flags": {"op": "in_range", "path": "a", "lo": 1.0, "hi": 2.0},
    "nan literal": {"op": "==", "path": "a", "value": float("nan")},
    "inf literal": {"op": "<", "path": "a", "value": float("inf")},
    "-inf in a set": {"op": "in", "path": "a", "values": [1.0, -float("inf")]},
    "a path with a space": {"op": "exists", "path": "a b"},
    "an empty path": {"op": "exists", "path": ""},
    "a trailing dot": {"op": "exists", "path": "a."},
    "a leading dot": {"op": "exists", "path": ".a"},
    "an empty segment": {"op": "exists", "path": "a..b"},
    "a digit start": {"op": "exists", "path": "1a"},
    "a dollar": {"op": "exists", "path": "$a"},
    "a hyphen": {"op": "exists", "path": "a-b"},
    "a non-ASCII letter": {"op": "exists", "path": "\u00e9"},
    "a bracket index": {"op": "exists", "path": "a[0]"},
    "both quote kinds": {"op": "==", "path": "a", "value": "it's \"x\""},
    "both quote kinds in a set": {"op": "in", "path": "a", "values": ["ok", "'\""]},
    "an unknown op": {"op": "contains", "path": "a", "value": "x"},
    "no op": {"path": "a"},
    "a missing value": {"op": "==", "path": "a"},
    "an extra field": {"op": "exists", "path": "a", "note": "x"},
    "a null const": {"op": "const", "value": None},
    "a const without a value": {"op": "const"},
    "a list literal": {"op": "==", "path": "a", "value": [1.0]},
    "a nested bad child": {"op": "not", "arg": {"op": "and", "args": [LEAF]}},
    "a bad child in args": {"op": "or", "args": [LEAF, {"op": "exists", "path": "1"}]},
}


@pytest.mark.parametrize("name", BAD_ASTS)
def test_invalid_asts_are_refused_at_construction(name):
    with pytest.raises(ValidationError):
        ADAPTER.validate_python(BAD_ASTS[name])


@pytest.mark.parametrize("word", KEYWORDS)
def test_a_one_segment_path_may_not_be_a_keyword(word):
    with pytest.raises(ValidationError):
        CondPath(op="exists", path=word)
    assert CondPath(op="exists", path=f"{word}.x").path == f"{word}.x"
    assert CondPath(op="exists", path=f"x.{word}").path == f"x.{word}"
    assert CondPath(op="exists", path=f"{word}_").path == f"{word}_"


def test_the_models_are_frozen_and_use_tuples():
    cond = build({"op": "and", "args": [LEAF, {"op": "in", "path": "b", "values": [1.0, "x"]}]})
    assert isinstance(cond, CondBool) and isinstance(cond.args, tuple) and isinstance(cond.args[1].values, tuple)
    with pytest.raises(ValidationError):
        cond.args = ()
    assert isinstance(build({"op": "not", "arg": LEAF}), CondNot)
    assert isinstance(build({"op": "const", "value": True}), CondConst)
    assert isinstance(build({"op": "==", "path": "a", "value": 1.0}), CondCmp)
    assert isinstance(build({"op": "in", "path": "a", "values": [1.0]}), CondIn)


def test_literals_keep_their_types():
    cond = build({"op": "in", "path": "a", "values": [True, 1, 1.5, "x", None, False]})
    assert [type(v) for v in cond.values] == [bool, float, float, str, type(None), bool]
    assert type(build({"op": "==", "path": "a", "value": 3}).value) is float


def test_a_string_literal_is_nfc_normalised_like_every_string_of_the_ir():
    assert build({"op": "==", "path": "a", "value": "e\u0301"}).value == "\u00e9"


def test_degenerate_but_valid_ranges():
    for lo_inc, hi_inc in ((True, True), (False, False)):
        build({"op": "in_range", "path": "a", "lo": 3.0, "hi": 3.0, "lo_inc": lo_inc, "hi_inc": hi_inc})
    assert evaluate(parse("a in (3, 3)"), {"a": 3}) is False and evaluate(parse("a in [3, 3]"), {"a": 3}) is True


# --- the round trip as a property ----------------------------------------------------------------------------------------------

IDENT = st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,5}", fullmatch=True)
PATH = st.lists(IDENT, min_size=1, max_size=3).map(".".join).filter(lambda p: p not in KEYWORDS)
FLOAT = st.floats(allow_nan=False, allow_infinity=False)
STRING = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=8).filter(lambda s: not ("'" in s and '"' in s))
LITERAL = st.one_of(STRING, FLOAT, st.booleans(), st.none())


@st.composite
def ranges(draw):
    lo, hi = draw(st.none() | FLOAT), draw(st.none() | FLOAT)
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    return CondRange(op=draw(st.sampled_from(["in_range", "not_in_range"])), path=draw(PATH), lo=lo, hi=hi,
                     lo_inc=False if lo is None else draw(st.booleans()), hi_inc=False if hi is None else draw(st.booleans()))


def leaves(with_const: bool = True):
    options = [
        st.builds(CondCmp, op=st.sampled_from(["==", "!=", "<", "<=", ">", ">="]), path=PATH, value=LITERAL),
        st.builds(CondIn, op=st.sampled_from(["in", "not_in"]), path=PATH,
                  values=st.lists(LITERAL, min_size=1, max_size=4).map(tuple)),
        ranges(),
        st.builds(CondPath, op=st.sampled_from(["exists", "is_null", "is_not_null"]), path=PATH),
    ]
    if with_const:
        options.append(st.builds(CondConst, op=st.just("const"), value=st.booleans()))
    return st.one_of(options)


def conds(with_const: bool = True):
    return st.recursive(
        leaves(with_const),
        lambda children: st.one_of(
            st.builds(CondNot, op=st.just("not"), arg=children),
            st.builds(CondBool, op=st.sampled_from(["and", "or"]), args=st.lists(children, min_size=2, max_size=3).map(tuple))),
        max_leaves=8)


@settings(max_examples=400, deadline=None)
@given(conds())
def test_parse_of_render_is_the_cond(cond):
    assert_round_trip(cond)


def test_the_round_trip_check_tells_a_number_from_a_boolean_and_one_zero_from_the_other(monkeypatch):
    """`CondCmp(value=1.0) == CondCmp(value=True)` in pydantic, so a renderer that wrote `true` for 1.0 satisfied
    `parse(render(c)) == c` and `render(parse(text)) == text`; only a comparison of JSON forms sees the difference."""
    real = conditions._literal
    monkeypatch.setattr(conditions, "_literal", lambda v: "true" if type(v) is float and v == 1.0 else real(v))
    cond = CondCmp(op="==", path="a", value=1.0)
    text = render(cond)
    assert text == "a == true" and parse(text) == cond and render(parse(text)) == text        # all that == and the text can see
    with pytest.raises(AssertionError):
        assert_round_trip(cond)
    monkeypatch.undo()
    assert_round_trip(cond)
    negative, positive = CondCmp(op="==", path="a", value=-0.0), CondCmp(op="==", path="a", value=0.0)
    assert negative == positive and not same(ast_of(negative), ast_of(positive))
    assert_round_trip(negative)                                                      # -0.0 keeps its sign through the text


@settings(max_examples=200, deadline=None)
@given(conds())
def test_a_cond_survives_json(cond):
    assert same(ast_of(ADAPTER.validate_json(ADAPTER.dump_json(cond))), ast_of(cond))
    assert same(ast_of(ADAPTER.validate_python(ast_of(cond))), ast_of(cond))


# --- the reference evaluator agrees on random inputs ---------------------------------------------------------------------------

SCALAR = st.one_of(st.none(), st.booleans(), st.integers(-10**12, 10**12), st.floats(), STRING)
INPUTS = st.recursive(SCALAR, lambda c: st.dictionaries(IDENT, c, max_size=3), max_leaves=6)


def literals_of(cond) -> list:
    if isinstance(cond, CondBool):
        return [x for c in cond.args for x in literals_of(c)]
    if isinstance(cond, CondNot):
        return literals_of(cond.arg)
    if isinstance(cond, CondCmp):
        return [cond.value]
    if isinstance(cond, CondIn):
        return list(cond.values)
    if isinstance(cond, CondRange):
        return [x for x in (cond.lo, cond.hi) if x is not None]
    return []


def place(out: dict, path: str, value) -> None:
    *head, last = path.split(".")
    node = out
    for part in head:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[last] = value


@st.composite
def input_mappings(draw, cond):
    """Inputs that sometimes hold the paths the condition reads, often with one of its own literals."""
    values = SCALAR | st.sampled_from(literals_of(cond) or [None])
    out: dict = draw(st.dictionaries(IDENT, INPUTS, max_size=2))
    for path in paths(cond):
        if draw(st.booleans()):
            place(out, path, draw(values))
    return out


@settings(max_examples=300, deadline=None)
@given(st.data())
def test_evaluate_agrees_with_the_reference_evaluator(data):
    cond = data.draw(conds(with_const=False))
    inputs = data.draw(input_mappings(cond))
    assert evaluate(cond, inputs) is REF.evaluate(to_reference(ast_of(cond)), inputs)


@settings(max_examples=300, deadline=None)
@given(st.data())
def test_evaluate_is_total_and_not_negates(data):
    cond = data.draw(conds())
    inputs = data.draw(input_mappings(cond))
    result = evaluate(cond, inputs)
    assert result is True or result is False
    assert evaluate(CondNot(op="not", arg=cond), inputs) is (not result)


@settings(max_examples=200, deadline=None)
@given(st.data())
def test_and_or_are_all_and_any(data):
    cond = data.draw(conds())
    other = data.draw(conds())
    inputs = data.draw(input_mappings(CondBool(op="and", args=(cond, other))))
    a, b = evaluate(cond, inputs), evaluate(other, inputs)
    assert evaluate(CondBool(op="and", args=(cond, other)), inputs) is (a and b)
    assert evaluate(CondBool(op="or", args=(cond, other)), inputs) is (a or b)
