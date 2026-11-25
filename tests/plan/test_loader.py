"""Tests of the content loader (docs/contracts/M3a.md section 2, M3-1): text normalisation, the YAML subset, the `$` grammar and
arithmetic, cookbooks, skill packs, the catalogue, the digests and their golden.

Every test is hermetic: it reads the repository's own content and the fixture roots under tests/fixtures/cookbooks, and it writes
only under pytest's tmp_path. Files are written as bytes, never with write_text: on Windows write_text turns LF into CRLF."""

from __future__ import annotations

import dataclasses
import decimal
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.checks.models import PLATFORM_CHECK_IDS
from ds_agents.plan import content as content_module
from ds_agents.plan.canonical import MAX_SAFE_INT, digest, jcs, round_computed
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.conditions import ROOTS
from ds_agents.plan.content import (
    ArithmeticFailure,
    ContentError,
    ContentIssue,
    DollarError,
    Form,
    SubstitutionError,
    check_place,
    classify,
    interpolate,
    load_yaml,
    normalise_text,
    resolve_arithmetic,
)
from ds_agents.plan.cookbooks import StepSpec, load_cookbook
from ds_agents.plan.skills import CheckInfo, Provides, load_pack
from ds_agents.plan.tables import load_table

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "cookbooks"
BASIC = FIXTURES / "basic"
GOLDEN = ROOT / "contracts" / "golden"
SCHEMAS = ROOT / "contracts" / "schemas"

PATH = "cookbooks/demo/x.md"


def put(path: Path, text: str | bytes) -> Path:
    """Write `text` as UTF-8 with LF line ends (bytes as given), whatever the platform."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def only(error: pytest.ExceptionInfo[ContentError]) -> ContentIssue:
    assert len(error.value.issues) == 1, error.value.issues
    return error.value.issues[0]


def where(text: str, needle: str, nth: int = 1) -> tuple[int, int]:
    """The 1-based (line, column) of the nth occurrence of `needle` in `text`."""
    index = -1
    for _ in range(nth):
        index = text.index(needle, index + 1)
    line = text.count("\n", 0, index) + 1
    return line, index - (text.rfind("\n", 0, index) + 1) + 1


# --- 2.1 text normalisation ------------------------------------------------------------------------------------------------


def test_crlf_becomes_lf_and_nothing_else_changes():
    assert normalise_text(b"a\r\nb\r\n\r\nc", path=PATH, require_nfc=False) == "a\nb\n\nc"
    assert normalise_text(b"a\nb\n", path=PATH, require_nfc=True) == "a\nb\n"
    assert normalise_text("é ✓ 日本".encode(), path=PATH, require_nfc=True) == "é ✓ 日本"


def test_a_bom_is_refused_at_line_1_column_1():
    with pytest.raises(ContentError) as error:
        normalise_text(b"\xef\xbb\xbfa: 1\n", path=PATH, require_nfc=True)
    issue = only(error)
    assert (issue.code, issue.path, issue.line, issue.column) == ("L001", PATH, 1, 1)
    assert "byte order mark" in issue.message


def test_a_lone_cr_is_refused_where_it_stands():
    with pytest.raises(ContentError) as error:
        normalise_text(b"a\nbc\rd\r\ne\n", path=PATH, require_nfc=False)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L001", 2, 3)


@pytest.mark.parametrize(
    "data", [b"ok\nbad \xff here\n", b"ok\nbad \xc3\x28 here\n", b"ok\nbad \xed\xa0\x80 here\n", b"ok\nbad \xc0\xaf here\n"]
)
def test_bad_utf8_is_refused_at_its_line(data):
    with pytest.raises(ContentError) as error:
        normalise_text(data, path=PATH, require_nfc=False)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L001", 2, 5)  # the column counts bytes: the sequence is undecodable


def test_nfc_is_required_only_when_asked_and_the_text_is_never_normalised():
    decomposed = "ok\nfine\ne\u0301x\n"
    assert normalise_text(decomposed.encode(), path=PATH, require_nfc=False) == decomposed
    with pytest.raises(ContentError) as error:
        normalise_text(decomposed.encode(), path=PATH, require_nfc=True)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L001", 3, 2)  # the combining mark is the first character off NFC
    assert "NFC" in issue.message


def test_the_bom_and_a_lone_cr_are_both_reported():
    with pytest.raises(ContentError) as error:
        normalise_text(b"\xef\xbb\xbfa\rb\n", path=PATH, require_nfc=False)
    assert [(i.code, i.line, i.column) for i in error.value.issues] == [("L001", 1, 1), ("L001", 1, 3)]


# --- ContentIssue and ContentError -----------------------------------------------------------------------------------------


def test_content_error_sorts_and_deduplicates_its_issues():
    def issue(code, path, line, column, message):
        return ContentIssue(code=code, path=path, line=line, column=column, message=message)

    issues = [
        issue("L004", "b.md", 3, 1, "z"),
        issue("L002", "a.md", None, None, "a"),
        issue("L004", "b.md", 3, 1, "a"),
        issue("L001", "b.md", 3, None, "m"),
        issue("L003", "a.md", 1, 5, "q"),
        issue("L002", "a.md", None, None, "a"),
    ]
    error = ContentError(issues)
    assert [(i.path, i.line, i.column, i.code, i.message) for i in error.issues] == [
        ("a.md", None, None, "L002", "a"),
        ("a.md", 1, 5, "L003", "q"),
        ("b.md", 3, None, "L001", "m"),
        ("b.md", 3, 1, "L004", "a"),
        ("b.md", 3, 1, "L004", "z"),
    ]
    assert isinstance(error, ValueError) and "L003" in str(error)


def test_content_error_needs_an_issue_and_an_issue_needs_a_code_and_a_positive_line():
    with pytest.raises(ValueError, match="at least one"):
        ContentError([])
    with pytest.raises(ValidationError):
        ContentIssue(code="X001", path="a.md", message="m")
    with pytest.raises(ValidationError):
        ContentIssue(code="L1", path="a.md", message="m")
    with pytest.raises(ValidationError):
        ContentIssue(code="L001", path="a.md", line=0, message="m")


# --- 2.2 the YAML subset ---------------------------------------------------------------------------------------------------

CORE = """\
yes_: yes
no_: no
on_: on
off_: off
date: 2026-11-01
hex: 0x1F
under: 1_000
inf: .inf
nan: .NaN
lead_zeros: 010
eight: 08
plus: +5
neg_zero: -0
expo: 1e3
dot_end: 5.
dot_start: .5
float_zero: 12.0
tilde: ~
null_: null
Null_: Null
NULL_: NULL
empty:
true_: true
True_: True
FALSE_: FALSE
mixed_case: tRuE
quoted_int: '123'
quoted_true: "true"
quoted_null: 'null'
"quoted key": 1
folded: >
  a
  b
"""


def test_only_the_core_scalars_resolve_and_yes_on_date_hex_stay_strings():
    data, _ = load_yaml(CORE, path=PATH, first_line=2)
    expected = {
        "yes_": "yes",
        "no_": "no",
        "on_": "on",
        "off_": "off",
        "date": "2026-11-01",
        "hex": "0x1F",
        "under": "1_000",
        "inf": ".inf",
        "nan": ".NaN",
        "lead_zeros": 10,
        "eight": 8,
        "plus": 5,
        "neg_zero": 0,
        "expo": 1000.0,
        "dot_end": 5.0,
        "dot_start": 0.5,
        "float_zero": 12.0,
        "tilde": None,
        "null_": None,
        "Null_": None,
        "NULL_": None,
        "empty": None,
        "true_": True,
        "True_": True,
        "FALSE_": False,
        "mixed_case": "tRuE",
        "quoted_int": "123",
        "quoted_true": "true",
        "quoted_null": "null",
        "quoted key": 1,
        "folded": "a b\n",
    }
    assert data == expected
    for key, value in expected.items():  # == does not tell 1 from 1.0 or True
        assert type(data[key]) is type(value), key


def test_a_scalar_that_matches_int_and_float_is_an_int_and_ints_keep_sign_and_leading_zeros():
    data, _ = load_yaml("a: 12\nb: -7\nc: +0012\nd: 0.0\ne: 1.\n", path=PATH, first_line=2)
    assert [type(data[k]) for k in "abcde"] == [int, int, int, float, float]
    assert [data[k] for k in "abc"] == [12, -7, 12]


def test_the_output_holds_only_json_types():
    data, _ = load_yaml("a: [1, 2.5, {b: [true, null, x]}]\nc: {d: e}\n", path=PATH, first_line=2)

    def check(value):
        assert type(value) in (dict, list, str, int, float, bool, type(None)), value
        if isinstance(value, dict):
            assert all(type(k) is str for k in value)
            [check(v) for v in value.values()]
        elif isinstance(value, list):
            [check(v) for v in value]

    check(data)
    assert data == {"a": [1, 2.5, {"b": [True, None, "x"]}], "c": {"d": "e"}}


def test_the_line_map_gives_the_file_line_where_each_entry_starts():
    text = "id: x\nparams:\n  a: 1\n  b:\n    - 1\n    - {k: v}\nflow: {p: 1, q: [2, 3]}\nlast: |\n  text\n"
    data, lines = load_yaml(text, path=PATH, first_line=2)
    assert lines == {
        (): 2,
        ("id",): 2,
        ("params",): 3,
        ("params", "a"): 4,
        ("params", "b"): 5,
        ("params", "b", 0): 6,
        ("params", "b", 1): 7,
        ("params", "b", 1, "k"): 7,
        ("flow",): 8,
        ("flow", "p"): 8,
        ("flow", "q"): 8,
        ("flow", "q", 0): 8,
        ("flow", "q", 1): 8,
        ("last",): 9,
    }
    assert data["params"]["b"] == [1, {"k": "v"}]


def test_first_line_shifts_every_line():
    _, lines = load_yaml("a: 1\nb:\n  c: 2\n", path=PATH, first_line=11)
    assert (lines[("a",)], lines[("b",)], lines[("b", "c")]) == (11, 12, 13)


def test_yaml_syntax_errors_are_l002_at_the_parsers_mark():
    with pytest.raises(ContentError) as error:
        load_yaml("a: 1\nb: c: d\n", path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.path, issue.line, issue.column) == ("L002", PATH, 3, 5)


@pytest.mark.parametrize(
    "text", ["a: [1, 2\n", "a: 'unterminated\n", "a: 1\n---\nb: 2\n", "a: {b: 1\n", "\ta: 1\n", "a: 1\n b: 2\n"]
)
def test_other_yaml_syntax_errors_are_l002(text):
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert issue.code == "L002" and issue.line is not None and issue.line >= 2


def test_a_character_yaml_cannot_read_is_l002_at_its_position():
    with pytest.raises(ContentError) as error:
        load_yaml("a: 1\nb: \x01\n", path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L002", 3, 4)


@pytest.mark.parametrize(
    "text,line,column",
    [
        ("a: !!int 5\n", 2, 4),  # an explicit tag
        ("a: !custom 5\n", 2, 4),
        ("a: !!python/object/apply:os.system [x]\n", 2, 4),
        ("a: !!set {x}\n", 2, 4),
        ("a: &x 1\n", 2, 4),  # an anchor
        ("a: [&x 1]\n", 2, 5),
    ],
)
def test_tags_and_anchors_are_l003(text, line, column):
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L003", line, column)


def test_an_alias_is_l003_and_so_is_its_anchor():
    with pytest.raises(ContentError) as error:
        load_yaml("a: &x 1\nb: *x\nc: *undefined\n", path=PATH, first_line=2)
    assert [(i.code, i.line, i.column) for i in error.value.issues] == [("L003", 2, 4), ("L003", 3, 4), ("L003", 4, 4)]
    assert "alias" in error.value.issues[1].message and "anchor" in error.value.issues[0].message


def test_a_duplicate_key_is_l003_at_the_second_occurrence():
    with pytest.raises(ContentError) as error:
        load_yaml("a: 1\nb:\n  c: 1\n  d: 2\n  c: 3\na: 4\n", path=PATH, first_line=2)
    assert [(i.code, i.line, i.column) for i in error.value.issues] == [("L003", 6, 3), ("L003", 7, 1)]
    assert "'c'" in error.value.issues[0].message and "first at line 4" in error.value.issues[0].message


def test_a_quoted_and_an_unquoted_spelling_of_one_key_are_duplicates_but_case_matters():
    with pytest.raises(ContentError):
        load_yaml('a: 1\n"a": 2\n', path=PATH, first_line=2)
    data, _ = load_yaml("a: 1\nA: 2\n", path=PATH, first_line=2)
    assert data == {"a": 1, "A": 2}


@pytest.mark.parametrize(
    "text", ["1: x\n", "true: x\n", "null: x\n", "~: x\n", "1.5: x\n", "? [a, b]\n: x\n", "? {a: b}\n: x\n", "? \n: x\n"]
)
def test_a_key_that_is_not_a_string_is_l003(text):
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line) == ("L003", 2) and "string" in issue.message


def test_keys_that_read_as_booleans_in_yaml_1_1_stay_strings():
    data, _ = load_yaml("on: 1\nyes: 2\noff: 3\nno: 4\n", path=PATH, first_line=2)
    assert data == {"on": 1, "yes": 2, "off": 3, "no": 4}


@pytest.mark.parametrize(
    "text,ok",
    [
        (f"a: {MAX_SAFE_INT}\n", True),
        (f"a: -{MAX_SAFE_INT}\n", True),
        (f"a: {MAX_SAFE_INT + 1}\n", False),
        (f"a: -{MAX_SAFE_INT + 1}\n", False),
        ("a: 99999999999999999999999999\n", False),
        (f"a: 000{MAX_SAFE_INT}\n", True),
        (f"a: [1, {MAX_SAFE_INT + 1}]\n", False),
        ("a: 9" + "9" * 5000 + "\n", False),
    ],
)
def test_an_int_beyond_2_pow_53_minus_1_is_l003(text, ok):
    if ok:
        load_yaml(text, path=PATH, first_line=2)
        return
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line) == ("L003", 2)


@pytest.mark.parametrize(
    "text,ok",
    [
        ("a: 1e999\n", False),
        ("a: -1e999\n", False),
        ("a: 1e308\n", True),
        ("a: 1e-999\n", True),
        ("a: 123456789012345678901234567890.5\n", True),
    ],
)
def test_a_float_that_is_not_finite_is_l003(text, ok):
    if ok:
        data, _ = load_yaml(text, path=PATH, first_line=2)
        assert isinstance(data["a"], float) and abs(data["a"]) < float("inf")
        return
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L003", 2, 4) and "finite" in issue.message


def test_every_l003_is_collected_and_the_issues_are_sorted():
    with pytest.raises(ContentError) as error:
        load_yaml("a: !!int 1\nb: 1e999\nb: &x 2\n3: z\n", path=PATH, first_line=2)
    assert [(i.line, i.column) for i in error.value.issues] == [(2, 4), (3, 4), (4, 1), (4, 4), (5, 1)]


@pytest.mark.parametrize("text", ["- a\n- b\n", "just a string\n", "42\n", "", "# only a comment\n", "null\n", "[a, b]\n"])
def test_a_root_that_is_not_a_mapping_is_l004(text):
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line) == ("L004", 2)


def test_yaml_nested_too_deeply_is_an_issue_not_a_crash():
    with pytest.raises(ContentError) as error:
        load_yaml("a: " + "[" * 3000 + "x" + "]" * 3000 + "\n", path=PATH, first_line=2)
    assert (only(error).code, only(error).line, only(error).column) == ("L003", 2, 35)  # M3a-D49: the 32nd bracket opens depth 33


# --- 2.3 the $ grammar ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,kind",
    [
        ("plain text", "literal"),
        ("", "literal"),
        ("2026-12-15", "literal"),
        ("1-2", "literal"),
        ("1 + 2", "literal"),
        ("-5", "literal"),
        ("cost $5", "literal"),
        ("$", "literal"),
        ("a $ b", "literal"),
        ("$UPPER", "literal"),
        ("$Params.x", "literal"),  # a `$` is a reference only before [a-z_]
        ("$params.horizon", "reference"),
        ("$steps.select.method.test", "reference"),
        ("$inputs.events", "reference"),
        ("$profile.outcome.type", "reference"),
        ("$prereg.holdout_fingerprint", "reference"),
        ("$project.deploy_stage", "reference"),
        ("$run.seed", "reference"),
        ("$params._x", "reference"),
        ("3 * $params.horizon", "arithmetic"),
        ("$params.a+$params.b", "arithmetic"),
        ("$params.m * 60 + 300", "arithmetic"),
        ("$params.a - 1", "arithmetic"),
        ("2 * 3 * $params.x - 1.5", "arithmetic"),
        ("-2 * $params.x", "arithmetic"),
        ("$params.a - -2", "arithmetic"),
        ("$params.a -2", "arithmetic"),
        ("1.5 + $params.a_1", "arithmetic"),
        ("size $params.n", "interpolated"),
        ("$params.a and $params.b", "interpolated"),
        ("-$params.x", "interpolated"),
        ("$params.a +", "interpolated"),
        ("$params.a * x", "interpolated"),
        ("$params.a / 2", "interpolated"),
        ("01 + $params.a", "interpolated"),
        ("$params.a * 1e3", "interpolated"),
        (" $params.a ", "interpolated"),
        ("$params.a\t*\t2", "interpolated"),
    ],
)
def test_classification_order(text, kind):
    assert classify(text).kind == kind


def test_a_form_names_its_parts():
    assert classify("$steps.select.method.test") == Form(kind="reference", root="steps", path=("select", "method", "test"))
    assert classify("$params.x.y") == Form(kind="reference", root="params", path=("x", "y"))
    assert classify("3 * $params.horizon") == Form(kind="arithmetic", params=("horizon",))
    assert classify("n=$params.n, m=$params.m, n again $params.n") == Form(kind="interpolated", params=("n", "m", "n"))
    assert classify("plain") == Form(kind="literal")


@pytest.mark.parametrize(
    "text",
    [
        "$diagnostics.n_points",
        "x $steps.a.b y",
        "$params",
        "2 * $diagnostics.season_length",
        "$steps",
        "$params.X",
        "$project",
        "see $_x",
        "$params. x",
        "$steps.1x",
        "$inputs",
        "$params.x and $steps.a.b",
        "$steps.x.y * 2",
        "$ref.a",
        "$p",
    ],
)
def test_a_dollar_that_starts_no_reference_is_refused(text):
    with pytest.raises(DollarError) as error:
        classify(text)
    assert "$" in str(error.value) and isinstance(error.value, ValueError)


@pytest.mark.parametrize(
    "text,place,ok",
    [
        ("5", "param_default", True),
        ("plain", "param_default", True),
        ("$project.deploy_stage", "param_default", True),
        ("$project.a.b", "param_default", False),
        ("$params.x", "param_default", False),
        ("5 * $params.x", "param_default", False),
        ("n $params.x", "param_default", False),
        ("$inputs.x", "param_default", False),
        ("$params.x", "budget", True),
        ("$params.x * 60 + 300", "budget", True),
        ("$steps.a.b", "budget", False),
        ("x $params.a", "budget", False),
        ("$project.x", "budget", False),
        ("$inputs.x", "budget", False),
        ("12", "budget", True),
        ("$params.x", "args", True),
        ("$inputs.x", "args", True),
        ("$steps.a.b.c", "args", True),
        ("$profile.a.b", "args", True),
        ("$prereg.a", "args", True),
        ("$run.seed", "args", True),
        ("3 * $params.x", "args", True),
        ("x $params.a", "args", True),
        ("literal", "args", True),
        ("$project.x", "args", False),
        ("$run.other", "args", False),
        ("$run.seed.x", "args", False),
        ("$params.x", "prereg", True),
        ("$steps.a.b", "prereg", True),
        ("x $params.a", "prereg", True),
        ("literal", "prereg", True),
        ("$inputs.x", "prereg", False),
        ("$profile.x", "prereg", False),
        ("3 * $params.x", "prereg", False),
        ("$prereg.x", "prereg", False),
        ("$run.seed", "prereg", False),
        ("x $params.a", "text", True),
        ("literal", "text", True),
        ("$params.x", "text", False),
        ("3 * $params.x", "text", False),
        ("$steps.a.b", "text", False),
        ("literal", "literal", True),
        ("x $params.a", "literal", False),
        ("$params.x", "literal", False),
        ("1 + $params.x", "literal", False),
    ],
)
def test_placement(text, place, ok):
    message = check_place(classify(text), place)
    assert (message is None) is ok, message


def test_check_place_rejects_a_place_it_does_not_know():
    with pytest.raises(ValueError, match="place"):
        check_place(classify("x"), "nowhere")


# --- 2.3 arithmetic ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,params,expected",
    [
        ("$params.m * 60 + 300", {"m": 15}, 1200),
        ("2 * 3 * $params.x - 1", {"x": 4}, 23),
        ("2 + 3 * $params.x", {"x": 4}, 14),
        ("$params.x - 2 - 3", {"x": 10}, 5),
        ("$params.x * -2", {"x": 3}, -6),
        ("$params.a - -2", {"a": 1}, 3),
        ("$params.a + $params.b", {"a": 0.1, "b": 0.2}, 0.3),
        ("$params.a * $params.b", {"a": 0.1, "b": 3}, 0.3),
        ("$params.x * 1.5", {"x": 2}, 3.0),
        ("$params.x * 60.0", {"x": 2}, 120.0),
        ("$params.x + 0", {"x": MAX_SAFE_INT}, MAX_SAFE_INT),
    ],
)
def test_arithmetic_is_exact_and_an_int_when_every_operand_is_an_int(text, params, expected):
    assert classify(text).kind == "arithmetic"
    result = resolve_arithmetic(text, params)
    assert result == expected and type(result) is type(expected)


def test_a_float_result_goes_through_round_computed():
    result = resolve_arithmetic("$params.a + $params.b + $params.c", {"a": 0.1, "b": 0.2, "c": 0.4})
    assert result == round_computed(0.7) == 0.7
    assert resolve_arithmetic("$params.a * 3", {"a": 0.1 + 0.2}) == round_computed(float(decimal.Decimal(repr(0.1 + 0.2)) * 3))


def test_arithmetic_does_not_read_the_global_decimal_context():
    with decimal.localcontext() as context:
        context.prec = 3
        context.rounding = decimal.ROUND_DOWN
        assert resolve_arithmetic("$params.a + $params.b", {"a": 1234567.1, "b": 0.1}) == 1234567.2
        assert resolve_arithmetic("$params.a * 7", {"a": 1234567}) == 8641969


@pytest.mark.parametrize("value", [True, False, None, "5", [1], {"a": 1}, (1,)])
def test_a_param_that_is_not_an_int_or_a_float_fails(value):
    with pytest.raises(ArithmeticFailure, match="'x'"):
        resolve_arithmetic("$params.x * 2", {"x": value})


def test_a_param_that_is_missing_is_a_different_error():
    with pytest.raises(SubstitutionError, match="'x'"):
        resolve_arithmetic("$params.x * 2", {"y": 1})
    assert not issubclass(SubstitutionError, ArithmeticFailure)


@pytest.mark.parametrize(
    "text,params",
    [
        ("$params.x + 1", {"x": MAX_SAFE_INT}),
        ("$params.x * 4", {"x": 2**52}),
        ("$params.x - 1", {"x": -MAX_SAFE_INT}),
        ("$params.x * 10", {"x": 1e308}),
        ("$params.x * $params.x", {"x": 1e200}),
        ("$params.x * 99999999999999999999", {"x": 10**9}),
    ],
)
def test_a_result_outside_i_json_fails(text, params):
    with pytest.raises(ArithmeticFailure):
        resolve_arithmetic(text, params)


def test_a_string_that_is_not_arithmetic_fails():
    with pytest.raises(ArithmeticFailure, match="arithmetic"):
        resolve_arithmetic("n=$params.x", {"x": 1})
    with pytest.raises(ArithmeticFailure, match="arithmetic"):
        resolve_arithmetic("plain", {})


# --- 2.3 interpolation -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value,text",
    [
        ("abc", "abc"),
        (5, "5"),
        (0.05, "0.05"),
        (True, "true"),
        (False, "false"),
        (None, "null"),
        (["a", "b"], '["a","b"]'),
        ({"k": 1}, '{"k":1}'),
        (1e21, "1e+21"),
        (2.0, "2"),
        ("é", "é"),
        ("", ""),
    ],
)
def test_interpolation_uses_the_string_itself_and_canonical_json_for_everything_else(value, text):
    assert interpolate("n=$params.n!", {"n": value}) == f"n={text}!"


def test_interpolation_replaces_each_maximal_match():
    params = {"n": 1, "n_rows": 2, "a": "x"}
    assert interpolate("$params.n_rows+1", params) == "2+1"
    assert interpolate("$params.n.x $params.n $params.a$params.a", params) == "1.x 1 xx"
    assert interpolate("no references here, $5 and $", params) == "no references here, $5 and $"


def test_interpolation_leaves_a_dollar_that_is_not_a_param_reference_alone_and_fails_on_a_missing_param():
    assert interpolate("$steps.a.b is $params.n", {"n": 3}) == "$steps.a.b is 3"
    with pytest.raises(SubstitutionError, match="'zz'"):
        interpolate("x $params.zz", {"n": 3})


# --- 2.4 and 2.5 cookbooks ---------------------------------------------------------------------------------------------------

GOOD_PATH = "cookbooks/demo/pick_method.md"
GOOD = lf(BASIC / GOOD_PATH)
TITLE_LINE = "title: Demo - pick a method from a decision table, then write it up\n"


def edit(old: str, new: str, text: str = GOOD) -> str:
    """`text` with its one occurrence of `old` replaced. The test is wrong if `old` is not there exactly once."""
    assert text.count(old) == 1, (text.count(old), old)
    return text.replace(old, new)


def load(root: Path, text: str = GOOD, rel: str = GOOD_PATH):
    return load_cookbook(put(root / rel, text), root=root)


def issues_of(root: Path, text: str, rel: str = GOOD_PATH) -> list[ContentIssue]:
    with pytest.raises(ContentError) as error:
        load(root, text, rel)
    return list(error.value.issues)


def expect(root: Path, text: str, expected: list[tuple[str, str, int, str]], rel: str = GOOD_PATH) -> None:
    """`expected` holds (code, needle, nth, message fragment): the loader reports exactly these issues, each at the line and
    column where the nth occurrence of its needle starts in `text`."""
    issues = issues_of(root, text, rel)
    want = [(code, *where(text, needle, nth), fragment) for code, needle, nth, fragment in expected]
    assert sorted((i.code, i.line, i.column) for i in issues) == sorted((c, ln, col) for c, ln, col, _ in want), issues
    for code, line, column, fragment in want:
        assert any(i.code == code and (i.line, i.column) == (line, column) and fragment in i.message for i in issues), (
            want,
            issues,
        )


def test_the_good_fixture_loads_with_every_field_of_the_contract(tmp_path):
    loaded = load(tmp_path)
    spec = loaded.spec
    assert (loaded.path, spec.id, spec.version, spec.area, spec.status, spec.tier_min) == (
        GOOD_PATH,
        "demo.pick_method",
        "1.0.0",
        "demo",
        "stable",
        "T1",
    )
    assert spec.desk == "analyst.statistics" and spec.match.keywords == ("pick a method", "which method")
    assert list(spec.params) == ["mode", "label", "size", "alpha", "flavour", "reviewer"]
    assert spec.params["mode"].required and spec.params["mode"].values == ("fast", "careful")
    assert "default" in spec.params["label"].model_fields_set and spec.params["label"].default is None  # `default: null`
    assert spec.params["size"].min == 1 and spec.params["size"].default == 10
    assert spec.params["flavour"].default == "$project.flavour"
    assert spec.params["reviewer"].required_if == "params.mode == 'careful'"
    assert spec.requires[0].contract == "tabular.v1" and spec.produces[2].deliverable is True
    assert spec.produces[0].schema_ == "method_choice.v1" and spec.produces[1].when == "params.mode == 'careful'"
    assert spec.preregistration.confirmatory_when == "params.mode == 'careful'"
    assert spec.preregistration.hypotheses[0].alpha == "$params.alpha" and spec.preregistration.baselines == ("naive",)
    assert [s.id for s in spec.steps] == ["ask", "profile", "pick", "resolve", "analyse", "report"]
    ask, profile, pick, resolve, analyse, report = spec.steps
    assert ask.gate.fields == ("label",) and ask.gate.default == {"label": None} and ask.gate.timeout_s == 3600
    assert profile.outputs[0].schema_ == "data_profile.v1" and profile.budget.wall_s == 60
    assert pick.args["table"] == "skills/demo.picking/tables/pick.csv" and pick.depends_on == ("profile",)
    assert resolve.inputs[0].from_ == "pick.choice" and resolve.on_exhausted == "ask_owner"
    assert analyse.skills[1].id == "demo.extra" and analyse.skills[1].when == "params.size >= 20"
    assert analyse.budget.wall_s == "$params.size * 60 + 300" and analyse.acceptance[1].check == "critic"
    assert analyse.retry.max_attempts == 2 and report.inputs[1].optional is True
    assert spec.budgets["T1"].usd == 0.5 and spec.budgets["T2"].wall_s == 1800
    assert spec.eta_priors["pick"].p90_s == 2 and spec.knowledge.argus == "never"
    assert spec.changelog[0].date == "2026-11-01" and spec.goldens == ("goldens/pick_known.yaml",)


def test_the_front_matter_is_kept_as_parsed_and_the_sections_are_the_procedure_headings(tmp_path):
    loaded = load(tmp_path)
    front = GOOD.split("---\n", 2)[1]
    data, _ = load_yaml(front, path=GOOD_PATH, first_line=2)
    assert jcs(loaded.front_matter) == jcs(data) and set(loaded.front_matter) == set(type(loaded.spec).model_fields)
    assert loaded.sections == {
        "ask": "### `ask`\n\nAsk for the label when none was given.",
        "profile": "### `profile`\n\nProfile the events without looking at the outcome.",
        "pick": "### `pick`\n\nLook up `skills/demo.picking/tables/pick.csv`, first match wins.",
        "resolve": (
            "### `resolve`\n\nOn a tie the planner picks among the options.\n\n#### Notes\n\n"
            "A level-4 heading stays inside the step's section."
        ),
        "analyse": "### `analyse`\n\nAnalyse in careful mode only.",
        "report": "### `report`\n\nWrite the summary.",
    }
    assert list(loaded.sections) == [s.id for s in loaded.spec.steps]


def test_the_cookbook_digest_is_the_digest_of_the_front_matter_and_the_body(tmp_path):
    front, body = GOOD.split("---\n", 1)[1].split("\n---\n", 1)
    data, _ = load_yaml(front + "\n", path=GOOD_PATH, first_line=2)
    assert body.startswith("\n# Demo: pick a method\n") and body.endswith("None.\n")
    expected = hashlib.sha256(jcs({"body": body, "front_matter": data})).hexdigest()
    assert load(tmp_path).digest == expected == digest({"front_matter": data, "body": body})
    assert re.fullmatch("[0-9a-f]{64}", expected)


def with_title_last(text: str) -> str:
    return edit(TITLE_LINE, "", text).replace('"}\n---\n\n# Demo', '"}\n' + TITLE_LINE + "---\n\n# Demo", 1)


SAME_DIGEST = {
    "keys_in_another_order": lambda: with_title_last(GOOD),
    "extra_spaces_and_blank_lines": lambda: edit("status: stable\n", "status:     stable   \n\n\n"),
    "comments": lambda: edit("tier_min: T1\n", "# a whole-line comment\ntier_min: T1   # and one after the value\n"),
    "quoted_scalars": lambda: edit("status: stable\n", 'status: "stable"\n'),
    "flow_instead_of_block": lambda: edit("\nskills: [demo.picking]\n", "\nskills:\n  - demo.picking\n"),
    "block_instead_of_flow": lambda: edit("  intents: [demo_pick]\n", "  intents:\n    - demo_pick\n"),
    "crlf_line_ends": lambda: GOOD.replace("\n", "\r\n"),
    "mixed_line_ends": lambda: edit("status: stable\n", "status: stable\r\n"),
}


@pytest.mark.parametrize("name", SAME_DIGEST)
def test_the_digest_ignores_key_order_whitespace_comments_style_and_line_ends(tmp_path, name):
    base = load(tmp_path / "base")
    other_text = SAME_DIGEST[name]()
    path = tmp_path / "other" / GOOD_PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(other_text.encode("utf-8"))  # bytes, so that CRLF stays CRLF
    other = load_cookbook(path, root=tmp_path / "other")
    assert other.digest == base.digest and other.spec == base.spec and other.sections == base.sections


CHANGED_DIGEST = {
    "a_version": lambda: edit("id: demo.pick_method\nversion: 1.0.0\n", "id: demo.pick_method\nversion: 1.0.1\n"),
    "a_number": lambda: edit("default: 10,", "default: 11,"),
    "a_float": lambda: edit("min: 0.001", "min: 0.002"),
    "a_string": lambda: edit("title: Demo - pick", "title: Demo - Pick"),
    "a_list_item": lambda: edit("keywords: [pick a method, which method]", "keywords: [pick a method, which methods]"),
    "a_condition": lambda: edit("params.size >= 20", "params.size >= 21"),
    "a_body_letter": lambda: edit("A small cookbook", "a small cookbook"),
    "a_trailing_body_space": lambda: edit("Write the summary.\n", "Write the summary. \n"),
    "a_final_newline": lambda: GOOD + "\n",
    "a_body_line_removed": lambda: edit("None.\n", ""),
    "a_heading": lambda: edit("## Pitfalls", "## Pitfall"),
}


@pytest.mark.parametrize("name", CHANGED_DIGEST)
def test_the_digest_changes_with_any_value_or_body_byte(tmp_path, name):
    assert load(tmp_path / "a", CHANGED_DIGEST[name]()).digest != load(tmp_path / "b").digest


def test_all_the_changed_digests_differ_from_each_other(tmp_path):
    digests = {name: load(tmp_path / name, make()).digest for name, make in CHANGED_DIGEST.items()}
    assert len(set(digests.values())) == len(digests)


def test_a_cookbook_with_crlf_line_ends_gives_the_same_loaded_cookbook_as_the_lf_one(tmp_path):
    lf_copy = load(tmp_path / "lf")
    crlf = tmp_path / "crlf" / GOOD_PATH
    crlf.parent.mkdir(parents=True)
    crlf.write_bytes(GOOD.replace("\n", "\r\n").encode("utf-8"))
    assert b"\r\n" in crlf.read_bytes() and load_cookbook(crlf, root=tmp_path / "crlf") == lf_copy


def test_a_bom_a_lone_cr_and_bad_utf8_are_l001_with_their_position(tmp_path):
    path = tmp_path / GOOD_PATH
    path.parent.mkdir(parents=True)
    for data, code_position in (
        (b"\xef\xbb\xbf" + GOOD.encode(), (1, 1)),
        (edit("status: stable\n", "status: stable\rx\n").encode(), where(edit("status: stable\n", "status: stable\rx\n"), "\r")),
        (GOOD.encode().replace(b"Purpose", b"Purp\xffse"), (where(GOOD, "Purpose")[0], where(GOOD, "Purpose")[1] + 4)),
    ):
        path.write_bytes(data)
        with pytest.raises(ContentError) as error:
            load_cookbook(path, root=tmp_path)
        issue = only(error)
        assert (issue.code, issue.path, issue.line, issue.column) == ("L001", GOOD_PATH, *code_position)


def test_a_cookbook_that_is_not_nfc_is_l001_in_the_front_matter_and_in_the_body(tmp_path):
    for text in (edit("title: Demo - pick", "title: Demo é - pick"), edit("A small cookbook", "A small cookbook é")):
        expect(tmp_path, text, [("L001", "́", 1, "NFC")])


def test_the_yes_no_on_off_words_and_dates_stay_strings_in_a_cookbook(tmp_path):
    text = edit("keywords: [pick a method, which method]", "keywords: [yes, no, on, off, 2026-12-15, 0x1F, .inf]")
    loaded = load(tmp_path, text)
    assert loaded.spec.match.keywords == ("yes", "no", "on", "off", "2026-12-15", "0x1F", ".inf")
    assert loaded.spec.changelog[0].date == "2026-11-01" and isinstance(loaded.front_matter["changelog"][0]["date"], str)


# --- every code, with its line and column ------------------------------------------------------------------------------------

YAML_ERRORS = [
    pytest.param("  intents: [demo_pick]", "\tintents: [demo_pick]", [("L002", "\tintents", 1, "YAML syntax")], id="L002-a-tab"),
    pytest.param(
        "id: demo.pick_method\nversion: 1.0.0\n",
        "id: demo.pick_method\nversion: a: b\n",
        [("L002", ": b", 1, "YAML syntax")],
        id="L002-a-second-colon",
    ),
    pytest.param(
        "status: stable\n",
        "status: stable\nstatus: draft\n",
        [("L003", "status: draft", 1, "duplicate key 'status' (first at line 6)")],
        id="L003-a-duplicate-key",
    ),
    pytest.param("title: Demo - pick", "title: !!str Demo - pick", [("L003", "!!str", 1, "tag")], id="L003-a-tag"),
    pytest.param(
        "area: demo\n",
        "area: &a demo\nstatus_alias: *a\n",
        [("L003", "&a", 1, "anchor"), ("L003", "*a", 1, "alias")],
        id="L003-an-anchor-and-an-alias",
    ),
    pytest.param("min: 0.001", "min: 1e999", [("L003", "1e999", 1, "finite")], id="L003-a-non-finite-number"),
    pytest.param("default: 10,", "default: 9007199254740993,", [("L003", "9007199254740993", 1, "2**53")], id="L003-a-huge-int"),
    pytest.param(
        "status: stable\n", "status: stable\n3: z\n", [("L003", "3: z", 1, "key must be a string")], id="L003-a-non-string-key"
    ),
    pytest.param(
        TITLE_LINE, 'title: "Demo \\ud800"\n', [("L003", '"Demo \\ud800"', 1, "lone surrogate")], id="L003-a-lone-surrogate"
    ),
]


@pytest.mark.parametrize("old,new,expected", YAML_ERRORS)
def test_yaml_problems_are_l002_and_l003_at_their_position(tmp_path, old, new, expected):
    expect(tmp_path, edit(old, new), expected)


SHAPE_ERRORS = [
    pytest.param(TITLE_LINE, "", [("L004", "id: demo.pick_method", 1, "title")], id="a-missing-field-is-at-the-first-key"),
    pytest.param(
        "area: demo\n", "area: demo\nbogus: 1\n", [("L004", "bogus", 1, "Extra inputs are not permitted")], id="an-unknown-field"
    ),
    pytest.param("status: stable", "status: beta", [("L004", "status", 1, "status")], id="a-status-outside-the-literal"),
    pytest.param("tier_min: T1", "tier_min: T0", [("L004", "tier_min", 1, "tier_min")], id="T0-is-never-a-tier_min"),
    pytest.param(
        "title: Demo - pick",
        "title: 5\ndescription_of: Demo - pick",
        [("L004", "title: 5", 1, "valid string"), ("L004", "description_of", 1, "Extra")],
        id="a-number-where-a-string-is-needed",
    ),
    pytest.param(
        "desk: analyst.statistics\nmatch",
        "desk: statistics\nmatch",
        [("L004", "desk: statistics", 1, "pattern")],
        id="a-cookbook-desk-is-agent.desk",
    ),
    pytest.param(
        "id: demo.pick_method\nversion: 1.0.0\n",
        "id: demo.pick_method\nversion: v1\n",
        [("L004", "version: v1", 1, "pattern")],
        id="a-version-that-is-not-semver",
    ),
    pytest.param(
        "size: {type: int, min: 1, default: 10,",
        "size: {type: int, min: 1, default: 10, required: true,",
        [("L004", "size: {type: int, min: 1, default: 10, required", 1, "exactly one of")],
        id="a-param-with-required-and-default",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        "label: {type: string,",
        [("L004", "label: {type: string,", 1, "exactly one of")],
        id="a-param-with-no-way-to-get-a-value",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        "label: {type: string, required: false,",
        [("L004", "label: {type: string, required: false,", 1, "exactly one of")],
        id="required-false-is-not-a-default",
    ),
    pytest.param(
        "flavour: {type: enum, values: [plain, spicy], default: $project.flavour,",
        "flavour: {type: enum, default: plain,",
        [("L004", "flavour:", 1, "non-empty `values`")],
        id="an-enum-without-values",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        "label: {type: string, default: null, values: [a],",
        [("L004", "label: {type", 1, "enum params only")],
        id="values-on-a-string-param",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        "label: {type: string, default: null, min: 1,",
        [("L004", "label: {type", 1, "int and float")],
        id="min-on-a-string-param",
    ),
    pytest.param(
        "alpha: {type: float, default: 0.05, min: 0.001, max: 0.2,",
        "alpha: {type: float, default: 0.05, min: 0.3, max: 0.2,",
        [("L004", "alpha:", 1, "above `max`")],
        id="min-above-max",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        'label: {type: "list[number]", default: null,',
        [("L004", 'type: "list', 1, "pattern")],
        id="a-param-type-outside-the-grammar",
    ),
    pytest.param(
        "  size: {type: int", "  Size: {type: int", [("L004", "Size:", 1, "pattern")], id="a-param-name-that-is-not-a-NAME"
    ),
    pytest.param(
        "required: true, description",
        "required: yes, description",
        [("L004", "required: yes", 1, "boolean")],
        id="yes-is-a-string-not-a-bool",
    ),
    pytest.param(
        "required: true, description", "required: 1, description", [("L004", "required: 1", 1, "boolean")], id="1-is-not-a-bool"
    ),
    pytest.param("max: 0.2,", "max: yes,", [("L004", "max: yes", 1, "number")], id="a-string-where-a-number-is-needed"),
    pytest.param(
        "{name: events, kind: dataset.tabular, contract: tabular.v1}",
        "{name: events, kind: dataset, contract: tabular.v1}",
        [("L004", "kind: dataset,", 1, "kind")],
        id="an-artifact-kind-outside-the-list",
    ),
    pytest.param(
        "contract: tabular.v1}",
        "contract: Tabular}",
        [("L004", "contract: Tabular", 1, "pattern")],
        id="a-contract-that-is-not-a-SCHEMA_ID",
    ),
    pytest.param(
        "schema: method_choice.v1}\n  - {name: analysis",
        "schema: MethodChoice}\n  - {name: analysis",
        [("L004", "schema: MethodChoice", 1, "pattern")],
        id="a-schema-that-is-not-a-SCHEMA_ID",
    ),
    pytest.param(
        "{name: events, kind",
        "{name: Events, kind",
        [("L004", "name: Events", 1, "pattern")],
        id="a-requires-name-that-is-not-a-NAME",
    ),
    pytest.param("id: H1,", "id: h1,", [("L004", "id: h1", 1, "pattern")], id="a-hypothesis-id-that-is-not-H-digits"),
    pytest.param(
        "  confirmatory_when: \"params.mode == 'careful'\"\n",
        "",
        [("L004", "preregistration:", 1, "confirmatory_when")],
        id="a-preregistration-without-confirmatory_when",
    ),
    pytest.param("  - id: ask\n", "  - id: Ask\n", [("L004", "id: Ask", 1, "pattern")], id="a-step-id-that-is-not-a-NAME"),
    pytest.param(
        "    kind: gate\n",
        "    kind: gate\n    args: {x: 1}\n",
        [("L004", "id: ask", 1, "gate step has no `args`")],
        id="a-gate-step-with-args",
    ),
    pytest.param(
        "    tool: profiler.profile\n",
        "    tool: profiler.profile\n    agent: planner\n",
        [("L004", "id: profile\n", 1, "tool step has no `agent`")],
        id="a-tool-step-with-an-agent",
    ),
    pytest.param(
        "    tool: profiler.profile\n",
        "    tool: profiler.profile\n    skills: [demo.picking]\n",
        [("L004", "id: profile\n", 1, "tool step has no `skills`")],
        id="a-tool-step-with-skills",
    ),
    pytest.param(
        "    tool: profiler.profile\n",
        "    tool: profiler.profile\n    tools: [method.choose]\n",
        [("L004", "id: profile\n", 1, "tool step has no `tools`")],
        id="a-tool-step-with-tools",
    ),
    pytest.param(
        "    tool: profiler.profile\n",
        "    tool: profiler.profile\n    gate: {kind: approve, prompt: x, default: approve}\n",
        [("L004", "id: profile\n", 1, "`gate` appears only on a step of kind gate")],
        id="a-tool-step-with-a-gate",
    ),
    pytest.param(
        "      - {check: dq.rows_min, args: {min: 10}, on_fail: abort}\n",
        "      - {check: critic, rubric: skills/demo.picking/rubrics/pick.v1.md}\n",
        [("L004", "id: profile\n", 1, "tool step has no `critic`")],
        id="a-tool-step-with-a-critic",
    ),
    pytest.param(
        "    tool: tables.evaluate\n",
        "    tool: sandbox.exec.py\n",
        [("L004", "id: pick\n", 1, "sandbox.exec*")],
        id="a-tool-step-never-runs-a-sandbox-tool",
    ),
    pytest.param(
        "    kind: tool\n    tool: profiler.profile\n",
        "    kind: tool\n",
        [("L004", "id: profile\n", 1, "needs a `tool`")],
        id="a-tool-step-without-a-tool",
    ),
    pytest.param(
        "      table: skills/demo.picking/tables/pick.csv\n",
        "      table: $params.mode\n",
        [("L004", "id: pick\n", 1, "args.table")],
        id="tables.evaluate-needs-a-literal-table-path",
    ),
    pytest.param(
        "      table: skills/demo.picking/tables/pick.csv\n",
        "      table: tables/pick.csv\n",
        [("L004", "id: pick\n", 1, "args.table")],
        id="tables.evaluate-needs-a-pack-table-path",
    ),
    pytest.param(
        "      table: skills/demo.picking/tables/pick.csv\n",
        "      table: skills/demo.picking/tables/" + "p" * 147 + ".csv\n",          # a 151-character file name
        [("L004", "id: pick\n", 1, "args.table")],
        id="tables.evaluate-table-name-at-most-150-characters",
    ),
    pytest.param(
        "      inputs:\n        profile: {n_rows: $profile.n_rows}\n        task: {mode: $params.mode}\n",
        "      inputs: $params.mode\n",
        [("L004", "id: pick\n", 1, "args.inputs")],
        id="tables.evaluate-needs-an-inputs-mapping",
    ),
    pytest.param(
        "    agent: planner\n    skills: [demo.picking]\n",
        "    skills: [demo.picking]\n",
        [("L004", "id: resolve", 1, "needs an `agent`")],
        id="an-agent_task-without-an-agent",
    ),
    pytest.param(
        "  - id: report\n    kind: agent_task\n",
        "  - id: report\n    kind: map\n",
        [("L004", "id: report", 1, "needs `over` and `item`")],
        id="a-map-step-without-over-and-item",
    ),
    pytest.param(
        "  - id: report\n    kind: agent_task\n    agent: reporter\n",
        "  - id: report\n    kind: knowledge\n    agent: critic\n",
        [("L004", "id: report", 1, "absent or `researcher`")],
        id="a-knowledge-step-by-another-agent",
    ),
    pytest.param(
        "  - id: report\n    kind: agent_task\n",
        "  - id: report\n    kind: free\n",
        [("L004", "kind: free", 1, "no `free` step")],
        id="a-free-step-in-a-cookbook",
    ),
    pytest.param(
        '    kind: gate\n    when: "params.label is null"\n    gate:\n',
        '    kind: tool\n    tool: x.y\n    when: "params.label is null"\n    gate:\n',
        [("L004", "id: ask", 1, "`gate` appears only on a step of kind gate")],
        id="a-gate-on-a-step-that-is-not-a-gate",
    ),
    pytest.param(
        '    kind: gate\n    when: "params.label is null"\n    gate:\n      kind: question\n'
        '      prompt: "Which label should the demo use?"\n      fields: [label]\n      default: {label: null}\n'
        "      timeout_s: 3600\n",
        "    kind: gate\n",
        [("L004", "id: ask", 1, "needs a `gate`")],
        id="a-gate-step-without-a-gate",
    ),
    pytest.param(
        "    desk: statistics\n",
        "    desk: Stat-istics\n",
        [("L004", "id: analyse", 1, "`desk`")],
        id="a-short-desk-that-is-not-a-NAME",
    ),
    pytest.param(
        "    desk: statistics\n",
        "    desk: analyst.Statistics\n",
        [("L004", "id: analyse", 1, "`desk`")],
        id="a-long-desk-that-is-not-a-DESK",
    ),
    pytest.param(
        "max_attempts: 2, on: [transient, acceptance_failed]",
        "max_attempts: 0, on: [transient, acceptance_failed]",
        [("L004", "max_attempts: 0", 1, "greater than or equal to 1")],
        id="max_attempts-below-1",
    ),
    pytest.param(
        "max_attempts: 2, on: [transient, acceptance_failed]",
        "max_attempts: 2, on: [flaky]",
        [("L004", "flaky", 1, "Input should be")],
        id="a-retry-reason-outside-the-literal",
    ),
    pytest.param(
        "min_score: 0.7, blocking: true",
        "min_score: 1.5, blocking: true",
        [("L004", "{check: critic", 1, "between 0 and 1")],
        id="min_score-above-1",
    ),
    pytest.param(
        "min_score: 0.7, blocking: true",
        "min_score: -0.1, blocking: true",
        [("L004", "{check: critic", 1, "between 0 and 1")],
        id="min_score-below-0",
    ),
    pytest.param(
        "{check: critic, rubric: skills/demo.picking/rubrics/pick.v1.md,",
        "{check: critic,",
        [("L004", "{check: critic", 1, "needs a `rubric`")],
        id="a-critic-without-a-rubric",
    ),
    pytest.param(
        "rubric: skills/demo.picking/rubrics/pick.v1.md",
        "rubric: rubrics/pick.v1.md",
        [("L004", "{check: critic", 1, "needs a `rubric`")],
        id="a-rubric-that-is-not-a-pack-path",
    ),
    pytest.param(
        "{check: dq.rows_min, args: {min: 10}, on_fail: abort}",
        "{check: dq.rows_min, args: {min: 10}, on_fail: abort, rubric: skills/a.b/rubrics/c.md}",
        [("L004", "{check: dq.rows_min", 1, "belong to `check: critic`")],
        id="a-rubric-on-a-plain-check",
    ),
    pytest.param(
        "{check: dq.rows_min,",
        "{check: dq.rows.min,",
        [("L004", "{check: dq.rows.min", 1, "check id")],
        id="a-check-id-with-two-dots",
    ),
    pytest.param("{check: dq.rows_min,", "{check: Dq,", [("L004", "{check: Dq", 1, "check id")], id="a-check-id-without-a-dot"),
    pytest.param(
        "on_fail: gate}",
        "on_fail: degrade}",
        [("L004", "on_fail: degrade", 1, "'retry', 'gate', 'abort' or 'warn'")],
        id="on_fail-degrade-is-refused",
    ),
    pytest.param(
        "on_fail: gate}",
        "on_fail: degrade:ungrounded}",
        [("L004", "on_fail: degrade:ungrounded", 1, "'retry'")],
        id="on_fail-degrade-name-is-refused",
    ),
    pytest.param(
        "on_fail: gate}", "on_fail: perhaps}", [("L004", "on_fail: perhaps", 1, "'retry'")], id="on_fail-outside-the-literal"
    ),
    pytest.param(
        "tools: [method.choose]",
        "tools: [Method.Choose]",
        [("L004", "Method.Choose", 1, "pattern")],
        id="a-tool-name-that-is-not-a-TOOL_NAME",
    ),
    pytest.param(
        "    tool: profiler.profile\n",
        "    tool: Profiler\n",
        [("L004", "tool: Profiler", 1, "pattern")],
        id="a-tool-that-is-not-a-TOOL_NAME",
    ),
    pytest.param(
        "on_exhausted: ask_owner\n    eta_prior: {p50_s: 20",
        "on_exhausted: whenever\n    eta_prior: {p50_s: 20",
        [("L004", "on_exhausted: whenever", 1, "pattern")],
        id="an-on_exhausted-outside-the-pattern",
    ),
    pytest.param(
        "on_exhausted: ask_owner\n    eta_prior: {p50_s: 20",
        "on_exhausted: degrade:Bad\n    eta_prior: {p50_s: 20",
        [("L004", "on_exhausted: degrade:Bad", 1, "pattern")],
        id="a-degrade-name-that-is-not-a-NAME",
    ),
    pytest.param(
        "side_effect_max: L0",
        "side_effect_max: L9",
        [("L004", "side_effect_max: L9", 1, "side_effect_max")],
        id="a-side-effect-outside-the-literal",
    ),
    pytest.param("agent: planner\n", "agent: wizard\n", [("L004", "agent: wizard", 1, "agent")], id="an-agent-outside-the-list"),
    pytest.param(
        "depends_on: [profile]",
        "depends_on: [demo.profile]",
        [("L004", "demo.profile]", 1, "pattern")],
        id="a-cookbook-step-depends-on-a-dotted-id",
    ),
    pytest.param(
        "{name: events}, {name: choice, from: pick.choice}",
        "{name: events}, {name: choice, from: demo.pick.choice}",
        [("L004", "from: demo.pick.choice}", 1, "pattern")],
        id="a-cookbook-input-from-a-dotted-plan-id",
    ),
    pytest.param(
        "{name: events}, {name: choice, from: pick.choice}",
        "{name: events}, {name: choice, from: pick}",
        [("L004", "from: pick}", 1, "pattern")],
        id="a-from-without-an-output",
    ),
    pytest.param(
        "kind: method_choice.json, schema: method_choice.v1}]\n    tools: [method.choose]",
        "kind: method_choice.json, schema: method_choice.v1, deliverable: true}]\n    tools: [method.choose]",
        [("L004", "deliverable: true}]", 1, "Extra inputs")],
        id="deliverable-is-not-an-output-field",
    ),
    pytest.param(
        "kind: method_choice.json, schema: method_choice.v1}]\n    tools: [method.choose]",
        "kind: method_choice.json, schema: Bad}]\n    tools: [method.choose]",
        [("L004", "schema: Bad", 1, "pattern")],
        id="an-output-schema-that-is-not-a-SCHEMA_ID",
    ),
    pytest.param(
        "      kind: question\n",
        "      kind: approve\n",
        [("L004", "gate:\n", 1, "approve ask needs the default")],
        id="an-approve-ask-without-an-approve-or-reject-default",
    ),
    pytest.param(
        '      kind: question\n      prompt: "Which label should the demo use?"\n      fields: [label]\n'
        "      default: {label: null}\n",
        '      kind: choose\n      prompt: "Which?"\n      options: [only]\n',
        [("L004", "gate:\n", 1, "at least two options")],
        id="a-choose-ask-with-one-option",
    ),
    pytest.param(
        '      kind: question\n      prompt: "Which label should the demo use?"\n      fields: [label]\n'
        "      default: {label: null}\n",
        '      kind: choose\n      prompt: "Which?"\n      options: [a, b]\n      default: c\n',
        [("L004", "gate:\n", 1, "one of its options")],
        id="a-choose-default-outside-the-options",
    ),
    pytest.param(
        "default: {label: null}",
        "default: {other: null}",
        [("L004", "gate:\n", 1, "keys within `fields`")],
        id="a-question-default-with-a-key-outside-the-fields",
    ),
    pytest.param(
        "default: {label: null}", "default: [label]", [("L004", "gate:\n", 1, "mapping")], id="a-question-default-that-is-a-list"
    ),
    pytest.param(
        "timeout_s: 3600",
        "timeout_s: 0",
        [("L004", "timeout_s: 0", 1, "greater than or equal to 1")],
        id="a-gate-timeout-below-1",
    ),
    pytest.param(
        "fields: [label]", "fields: [label, label]", [("L004", "gate:\n", 1, "unique")], id="a-question-with-a-repeated-field"
    ),
    pytest.param(
        "fields: [label]", "fields: [Label]", [("L004", "Label", 1, "pattern")], id="a-question-field-that-is-not-a-NAME"
    ),
    pytest.param(
        "      fields: [label]\n      default: {label: null}\n",
        "      fields: [free_text]\n",
        [("L004", "gate:\n", 1, "only a parameter question may omit it")],
        id="a-run-time-question-without-a-default",
    ),
    pytest.param(
        "      fields: [label]\n      default: {label: null}\n",
        "      fields: []\n",
        [("L004", "gate:\n", 1, "only a parameter question may omit it")],
        id="a-question-without-fields-is-no-parameter-question",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: $params.size, wall_s: 600}",
        [("L004", "T1:", 1, "budgets.T1.usd"), ("L007", "usd: $params", 1, "not allowed here")],
        id="a-budgets-usd-that-is-a-reference",
    ),
    pytest.param(
        "  T2: {usd: 1.5, wall_s: 1800}",
        "  T2: {usd: 1.5}",
        [("L004", "T2:", 1, "budgets.T2.wall_s")],
        id="a-budgets-entry-without-wall_s",
    ),
    pytest.param(
        "  T2: {usd: 1.5, wall_s: 1800}",
        "  T2: {wall_s: 1800}",
        [("L004", "T2:", 1, "budgets.T2.usd")],
        id="a-budgets-entry-without-usd",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: -0.5, wall_s: 600}",
        [("L004", "T1:", 1, "budgets.T1.usd")],
        id="a-negative-budgets-usd",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: -1}",
        [("L004", "T1:", 1, "budgets.T1.wall_s")],
        id="a-negative-budgets-wall_s",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: 600.5}",
        [("L004", "wall_s: 600.5", 1, "an int")],
        id="a-fractional-budgets-wall_s",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: true}",
        [("L004", "wall_s: true", 1, "an int")],
        id="a-bool-budgets-wall_s",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: true, wall_s: 600}",
        [("L004", "usd: true", 1, "a number")],
        id="a-bool-budgets-usd",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: $params.size}",
        [("L004", "T1:", 1, "budgets.T1.wall_s"), ("L007", "wall_s: $params", 2, "not allowed here")],
        id="a-budgets-wall_s-that-is-a-reference",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}", "  T4: {usd: 0.5, wall_s: 600}", [("L004", "T4:", 1, "T1")], id="a-tier-outside-T1-T2-T3"
    ),
    pytest.param(
        "budget: {wall_s: 60}",
        "budget: {wall_s: 60, vcpu: 2}",
        [("L004", "vcpu", 1, "Extra inputs")],
        id="a-budget-field-that-is-unknown",
    ),
    pytest.param(
        "eta_prior: {p50_s: 20, p90_s: 60}",
        "eta_prior: {p50_s: -20, p90_s: 60}",
        [("L004", "p50_s: -20", 1, "greater than or equal to 0")],
        id="a-negative-p50",
    ),
    pytest.param(
        "date: 2026-11-01",
        "date: 2026-1-01",
        [("L004", "date: 2026-1-01", 1, "pattern")],
        id="a-changelog-date-without-two-digit-fields",
    ),
    pytest.param(
        "{version: 1.0.0, date",
        "{version: 1.0, date",
        [("L004", "version: 1.0,", 1, "valid string")],
        id="a-changelog-version-that-is-a-float",
    ),
    pytest.param(
        'noetrix_queries: ["picking a method from a decision table"]\n  argus: never',
        "noetrix_queries: []\n  argus: always",
        [("L004", "argus: always", 1, "argus")],
        id="an-argus-mode-outside-the-literal",
    ),
]


@pytest.mark.parametrize("old,new,expected", SHAPE_ERRORS)
def test_front_matter_shape_problems_are_l004_at_the_offending_node(tmp_path, old, new, expected):
    expect(tmp_path, edit(old, new), expected)


def test_the_front_matter_must_be_a_mapping_and_not_empty(tmp_path):
    for body in ("- a\n- b\n", "just text\n", ""):
        issues = issues_of(tmp_path, f"---\n{body}---\n\nbody\n")
        assert [(i.code, i.line) for i in issues] == [("L004", 2)]


def test_a_duplicate_step_id_and_a_plan_id_over_128_characters_are_l004(tmp_path):
    issues = issues_of(tmp_path, edit("  - id: report\n", "  - id: pick\n"))
    assert any(
        i.code == "L004"
        and "duplicate step id 'pick' (first at step 3)" in i.message
        and (i.line, i.column) == where(edit("  - id: report\n", "  - id: pick\n"), "id: pick\n", 2)
        for i in issues
    )
    long_id = "r" * (128 - len("demo.pick_method.") + 1)
    text = edit("  - id: report\n", f"  - id: {long_id}\n")
    issues = issues_of(tmp_path, text)
    assert any(
        i.code == "L004" and "longer than 128" in i.message and (i.line, i.column) == where(text, f"id: {long_id}")
        for i in issues
    )
    just_fits = "r" * (128 - len("demo.pick_method."))
    text = (
        edit("  - id: report\n", f"  - id: {just_fits}\n")
        .replace("`report`", f"`{just_fits}`")
        .replace("  report:", f"  {just_fits}:")
    )
    assert load(tmp_path / "fits", text).spec.steps[-1].id == just_fits


def test_two_critic_entries_in_a_step_are_l004(tmp_path):
    critic = "      - {check: critic, rubric: skills/demo.picking/rubrics/pick.v1.md, min_score: 0.7, blocking: true}\n"
    expect(tmp_path, edit(critic, critic + critic), [("L004", "id: analyse", 1, "at most one `check: critic`")])


# --- L005 --------------------------------------------------------------------------------------------------------------------


def test_the_file_must_open_and_close_its_front_matter_with_fence_lines(tmp_path):
    for text, fragment in (
        ("\n" + GOOD, "starts with a `---` line"),
        (GOOD[len("---\n") :], "starts with a `---` line"),
        (" ---\n" + GOOD[len("---\n") :], "starts with a `---` line"),
        ("", "starts with a `---` line"),
        ("--- \n" + GOOD[len("---\n") :], "starts with a `---` line"),
        (GOOD.replace("\n---\n", "\n--- \n", 1), "never closed"),
        ("---\nid: x\n", "never closed"),
    ):
        issues = issues_of(tmp_path, text)
        assert [(i.code, i.line, i.column) for i in issues] == [("L005", 1, 1)] and fragment in issues[0].message


def test_a_fence_that_ends_the_file_with_or_without_a_newline_closes_the_front_matter(tmp_path):
    front = GOOD.split("---\n", 2)[1]
    for tail in ("---", "---\n"):
        issues = issues_of(tmp_path, "---\n" + front + tail)
        assert {i.code for i in issues} == {"L012"}  # it loads as far as the body, which has no headings


def test_the_path_is_cookbooks_area_name_and_the_area_is_the_directory_and_the_id_prefix(tmp_path):
    expect(
        tmp_path,
        GOOD,
        [
            ("L005", "id: demo.pick_method", 1, "other.pick_method, not demo.pick_method"),
            ("L005", "area: demo", 1, "directory 'other'"),
        ],
        rel="cookbooks/other/pick_method.md",
    )
    expect(tmp_path, GOOD, [("L005", "id: demo.pick_method", 1, "demo.elsewhere")], rel="cookbooks/demo/elsewhere.md")
    issues = issues_of(tmp_path, GOOD, rel="cookbooks/pick_method.md")
    assert [(i.code, i.line, i.column) for i in issues] == [("L005", None, None)] and "cookbooks/<area>/<name>.md" in issues[
        0
    ].message
    issues = issues_of(tmp_path, GOOD, rel="cookbooks/demo/deeper/pick_method.md")
    assert [(i.code, i.line) for i in issues] == [("L005", None)]
    issues = issues_of(tmp_path, GOOD, rel="elsewhere/demo/pick_method.md")
    assert [(i.code, i.line) for i in issues] == [("L005", None)]
    issues = issues_of(tmp_path, GOOD, rel="cookbooks/demo/pick_method.txt")
    assert [(i.code, i.line) for i in issues] == [("L005", None)]


def test_an_area_that_is_not_the_id_prefix_is_l005(tmp_path):
    expect(tmp_path, edit("area: demo\n", "area: other\n"), [("L005", "area: other", 1, "directory 'demo'")])


def test_a_digest_key_is_l005_and_nothing_else(tmp_path):
    expect(tmp_path, edit("area: demo\n", "area: demo\ndigest: " + "0" * 64 + "\n"), [("L005", "digest:", 1, "never authored")])


def test_a_digest_key_is_reported_next_to_a_shape_problem(tmp_path):
    text = edit("area: demo\n", "area: demo\ndigest: abc\n").replace(TITLE_LINE, "")
    expect(tmp_path, text, [("L005", "digest:", 1, "never authored"), ("L004", "id: demo.pick_method", 1, "title")])


def test_a_file_outside_the_root_and_a_symbolic_link_are_l005(tmp_path, monkeypatch):
    outside = put(tmp_path / "elsewhere" / "x.md", GOOD)
    with pytest.raises(ContentError) as error:
        load_cookbook(outside, root=tmp_path / "root")
    assert only(error).code == "L005" and "not under the content root" in only(error).message
    path = put(tmp_path / "root" / GOOD_PATH, GOOD)
    real = Path.is_symlink
    for link in (path, path.parent, path.parent.parent):
        monkeypatch.setattr(Path, "is_symlink", lambda self, link=link: self == link or real(self))
        with pytest.raises(ContentError) as error:
            load_cookbook(path, root=tmp_path / "root")
        issue = only(error)
        assert issue.code == "L005" and "symbolic links are not allowed" in issue.message
        assert issue.message.endswith(f"{link.relative_to(tmp_path / 'root').as_posix()} is a link")
    monkeypatch.undo()
    assert load_cookbook(path, root=tmp_path / "root").spec.id == "demo.pick_method"


def test_a_missing_file_is_an_os_error_not_a_content_issue(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_cookbook(tmp_path / GOOD_PATH, root=tmp_path)


# --- L006 --------------------------------------------------------------------------------------------------------------------

L006_CASES = [
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "$steps.pick.choice.tie =="',
        [("L006", 'when: "$steps.pick.choice.tie ==', 1, "at character")],
        id="a-condition-that-does-not-parse",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        "when: \"params.mode = 'careful'\"\n    agent: analyst",
        [("L006", 'when: "params.mode = ', 1, "expected")],
        id="a-single-equals-sign",
    ),
    pytest.param(
        "confirmatory_when: \"params.mode == 'careful'\"",
        'confirmatory_when: "steps.pick.choice.tie == true"',
        [("L006", "confirmatory_when", 1, "compile-time condition cannot read")],
        id="confirmatory_when-cannot-read-a-late-root",
    ),
    pytest.param(
        "confirmatory_when: \"params.mode == 'careful'\"",
        'confirmatory_when: "profile.n_rows > 5"',
        [("L006", "confirmatory_when", 1, "'profile'")],
        id="confirmatory_when-cannot-read-the-profile",
    ),
    pytest.param(
        "confirmatory_when: \"params.mode == 'careful'\"", 'confirmatory_when: "true"', [], id="confirmatory_when-may-be-true"
    ),
    pytest.param(
        "on_fail: gate}",
        'on_fail: gate, when: "steps.pick.choice.tie == true"}',
        [("L006", 'when: "steps.pick.choice.tie', 1, "compile-time condition cannot read")],
        id="an-acceptance-when-is-compile-time",
    ),
    pytest.param(
        "required_if: \"params.mode == 'careful'\"",
        "required_if: \"run.tier == 'T1'\"",
        [("L006", "required_if", 1, "`required_if` condition cannot read")],
        id="required_if-reads-params-only",
    ),
    pytest.param(
        "required_if: \"params.mode == 'careful'\"",
        'required_if: "params.nope == 1"',
        [("L006", "required_if", 1, "does not name a declared param")],
        id="required_if-names-an-undeclared-param",
    ),
    pytest.param(
        "contract: tabular.v1}",
        'contract: tabular.v1, when: "inputs.events exists"}',
        [("L006", 'when: "inputs.events exists"', 1, "compile-time condition cannot read")],
        id="a-requires-when-is-compile-time",
    ),
    pytest.param(
        "deliverable: true}",
        'deliverable: true, when: "steps.report.summary exists"}',
        [("L006", 'when: "steps.report.summary exists"', 1, "compile-time condition cannot read")],
        id="a-produces-when-is-compile-time",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        "when: \"params.nope == 'careful'\"\n    agent: analyst",
        [("L006", 'when: "params.nope', 1, "does not name a declared param")],
        id="a-step-when-names-an-undeclared-param",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        'when: "params == 1"\n    agent: analyst',
        [("L006", 'when: "params == 1', 1, "does not name a declared param")],
        id="a-bare-params-path",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        'when: "run.seed == 1"\n    agent: analyst',
        [("L006", 'when: "run.seed', 1, "only `run.tier`")],
        id="only-run.tier-can-be-read",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        'when: "goal.x == 1"\n    agent: analyst',
        [("L006", 'when: "goal.x', 1, "reads 'goal'")],
        id="a-root-outside-the-cookbook-roots",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        "when: \"run.tier == 'T2' and prefs.x == 1\"\n    agent: analyst",
        [],
        id="a-compile-time-step-when-reads-run.tier-and-prefs",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "$steps.pick.choice.tie == true and prefs.x == 1"',
        [("L006", 'when: "$steps.pick.choice.tie', 1, "may also read `params`")],
        id="a-late-condition-cannot-also-read-prefs",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        "when: \"$steps.pick.choice.tie == true and run.tier == 'T2'\"",
        [("L006", 'when: "$steps.pick.choice.tie', 1, "may also read `params`")],
        id="a-late-condition-cannot-also-read-run.tier",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        "when: \"$steps.pick.choice.tie == true and params.mode == 'careful'\"",
        [],
        id="a-late-condition-may-also-read-params",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "inputs.events exists or profile.n_rows > 5"',
        [],
        id="a-late-condition-may-read-inputs-and-the-profile",
    ),
    pytest.param(
        'when: "params.label is null"',
        'when: "steps.pick.choice.tie == true"',
        [("L006", 'when: "steps.pick.choice.tie', 1, "compile-time condition cannot read")],
        id="a-parameter-questions-when-is-compile-time",
    ),
    pytest.param(
        'when: "params.label is null"\n    gate:\n      kind: question\n      prompt: "Which label should the demo use?"\n'
        "      fields: [label]\n      default: {label: null}",
        'when: "steps.pick.choice.tie == true"\n    gate:\n      kind: question\n      prompt: "Which?"\n'
        "      fields: [free_text]\n      default: {}",
        [],
        id="a-run-time-questions-when-may-be-late",
    ),
    pytest.param(
        '{id: demo.extra, when: "params.size >= 20"}',
        '{id: demo.extra, when: "steps.pick.choice.tie == true"}',
        [("L006", 'when: "steps.pick.choice.tie', 1, "compile-time condition cannot read")],
        id="a-skill-ref-when-is-compile-time",
    ),
    pytest.param(
        "when: \"params.mode == 'careful'\"\n    agent: analyst",
        "when: \"$params.mode == 'careful'\"\n    agent: analyst",
        [],
        id="a-condition-path-may-start-with-a-dollar",
    ),
]


@pytest.mark.parametrize("old,new,expected", L006_CASES)
def test_conditions_are_parsed_and_read_only_the_roots_of_their_place_l006(tmp_path, old, new, expected):
    text = edit(old, new)
    if expected:
        expect(tmp_path, text, expected)
    else:
        load(tmp_path, text)


# --- L007 --------------------------------------------------------------------------------------------------------------------

L007_CASES = [
    pytest.param(
        'note: "label=$params.label"',
        'note: "n=$diagnostics.n_points"',
        [("L007", "note:", 1, "'diagnostics' is not a reference root")],
        id="an-unknown-root-in-a-string",
    ),
    pytest.param(
        'note: "label=$params.label"',
        "note: $diagnostics.n_points",
        [("L007", "note:", 1, "'diagnostics' is not a reference root")],
        id="an-unknown-root-as-a-whole-string",
    ),
    pytest.param(
        'note: "label=$params.label"',
        'note: "x $steps.pick.choice y"',
        [("L007", "note:", 1, "must be the whole string")],
        id="a-reference-inside-a-longer-string",
    ),
    pytest.param(
        'note: "label=$params.label"',
        'note: "x $steps.pick.choice"',
        [("L007", "note:", 1, "must be the whole string")],
        id="a-reference-at-the-end-of-a-longer-string",
    ),
    pytest.param(
        'note: "label=$params.label"',
        "note: $project.flavour",
        [("L007", "note:", 1, "`$project` reference is not allowed")],
        id="project-is-not-an-args-root",
    ),
    pytest.param(
        'note: "label=$params.label"',
        "note: $run.other",
        [("L007", "note:", 1, "`$run.seed` is the only")],
        id="only-run.seed-is-a-run-reference",
    ),
    pytest.param('note: "label=$params.label"', "note: $run.seed", [], id="run.seed-is-an-args-reference"),
    pytest.param('note: "label=$params.label"', "note: $prereg.alpha", [], id="prereg-is-an-args-root"),
    pytest.param('note: "label=$params.label"', "note: 2 * $params.size", [], id="arithmetic-is-allowed-in-args"),
    pytest.param(
        'note: "label=$params.label"', 'note: "cost $5 and $"', [], id="a-dollar-before-a-digit-or-nothing-is-a-literal"
    ),
    pytest.param(
        'title: "Ask for the label ($params.size rows)"',
        "title: $params.size",
        [("L007", "title: $params.size", 1, "reference is not allowed")],
        id="a-whole-reference-is-not-a-title",
    ),
    pytest.param(
        'title: "Ask for the label ($params.size rows)"',
        "title: 2 * $params.size",
        [("L007", "title: 2 *", 1, "arithmetic text is not allowed")],
        id="arithmetic-is-not-a-title",
    ),
    pytest.param(
        'prompt: "Which label should the demo use?"', 'prompt: "Which of $params.size?"', [], id="a-prompt-may-interpolate"
    ),
    pytest.param(
        'prompt: "Which label should the demo use?"',
        "prompt: $params.label",
        [("L007", "prompt:", 1, "reference is not allowed")],
        id="a-whole-reference-is-not-a-prompt",
    ),
    pytest.param(
        "budget: {wall_s: 60}",
        'budget: {wall_s: "t=$params.size"}',
        [("L007", "wall_s", 1, "interpolated text is not allowed")],
        id="interpolation-is-not-a-budget",
    ),
    pytest.param(
        "budget: {wall_s: 60}",
        "budget: {wall_s: $inputs.events}",
        [("L007", "wall_s", 1, "`$inputs` reference is not allowed")],
        id="inputs-is-not-a-budget-root",
    ),
    pytest.param("budget: {wall_s: 60}", "budget: {wall_s: $params.size}", [], id="a-whole-params-reference-is-a-budget"),
    pytest.param("budget: {wall_s: 60}", "budget: {wall_s: $params.size * 2 - 1}", [], id="arithmetic-is-a-budget"),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: 600, tokens: $steps.pick.choice}",
        [("L007", "tokens: $steps", 1, "`$steps` reference is not allowed")],
        id="the-budgets-of-the-cookbook-take-literals-only",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: 600, tokens: $params.size}",
        [("L007", "tokens: $params", 1, "`$params` reference is not allowed")],
        id="a-params-reference-is-not-a-cookbook-budget",
    ),
    pytest.param(
        "  T1: {usd: 0.5, wall_s: 600}",
        "  T1: {usd: 0.5, wall_s: 600, tokens: $params.size * 2}",
        [("L007", "tokens: $params", 1, "arithmetic text is not allowed")],
        id="arithmetic-is-not-a-cookbook-budget",
    ),
    pytest.param(
        'description: "how much care to take"',
        'description: "care for $params.size"',
        [("L007", "description", 1, "interpolated text is not allowed")],
        id="interpolation-is-not-a-description",
    ),
    pytest.param(
        'description: "how much care to take"',
        'description: "costs $params"',
        [("L007", "description", 1, "starts no reference")],
        id="a-dollar-params-without-a-name-is-a-stray-dollar",
    ),
    pytest.param(
        "primary_metric: $params.label",
        "primary_metric: $params.size * 2",
        [("L007", "primary_metric", 1, "arithmetic text is not allowed")],
        id="arithmetic-is-not-a-preregistration-value",
    ),
    pytest.param(
        "primary_metric: $params.label",
        "primary_metric: $inputs.events",
        [("L007", "primary_metric", 1, "`$inputs` reference is not allowed")],
        id="inputs-is-not-a-preregistration-root",
    ),
    pytest.param(
        "primary_metric: $params.label",
        "primary_metric: $prereg.alpha",
        [("L007", "primary_metric", 1, "`$prereg` reference is not allowed")],
        id="prereg-is-not-a-preregistration-root",
    ),
    pytest.param(
        "primary_metric: $params.label", "primary_metric: $steps.pick.choice.selected", [], id="steps-is-a-preregistration-root"
    ),
    pytest.param("baselines: [naive]", "baselines: [$params.label]", [], id="a-preregistration-list-item-may-be-a-reference"),
    pytest.param(
        "baselines: [naive]",
        "baselines: [$diagnostics.x]",
        [("L007", "$diagnostics.x", 1, "'diagnostics' is not a reference root")],
        id="a-preregistration-list-item-with-an-unknown-root",
    ),
    pytest.param(
        "size: {type: int, min: 1, default: 10,",
        "size: {type: int, min: 1, default: $steps.pick.choice,",
        [("L007", "default: $steps", 1, "`$steps` reference is not allowed")],
        id="a-param-default-cannot-be-a-step-reference",
    ),
    pytest.param(
        "size: {type: int, min: 1, default: 10,",
        "size: {type: int, min: 1, default: $params.alpha,",
        [("L007", "default: $params", 1, "`$params` reference is not allowed")],
        id="a-param-default-cannot-be-a-param-reference",
    ),
    pytest.param(
        "default: $project.flavour,",
        "default: $project.flavour.deep,",
        [("L007", "default: $project", 1, "one field")],
        id="a-project-default-names-one-field",
    ),
    pytest.param(
        "default: $project.flavour,",
        'default: "x $project.flavour",',
        [("L007", 'default: "x', 1, "must be the whole string")],
        id="a-project-default-is-the-whole-string",
    ),
    pytest.param(
        "label: {type: string, default: null,",
        "label: {type: json, default: [a, $project.x],",
        [("L007", "$project.x", 1, "`$project` reference is not allowed")],
        id="a-project-reference-inside-a-list-default-is-refused",
    ),
    pytest.param(
        "keywords: [pick a method, which method]",
        "keywords: [pick $params.size]",
        [("L007", "pick $params", 1, "interpolated text is not allowed")],
        id="interpolation-is-not-a-match-keyword",
    ),
    pytest.param(
        "fields: [label]",
        "fields: [$params.label]",
        [("L004", "$params.label]", 1, "pattern")],
        id="the-model-comes-first-a-field-is-a-NAME",
    ),
    pytest.param(
        'note: "label=$params.label"',
        'note: {nested: ["$steps.pick.choice.x", "ok"], deeper: {k: "$bad.x"}}',
        [("L007", 'k: "$bad.x"', 1, "'bad' is not a reference root")],
        id="nested-args-are-walked",
    ),
    pytest.param(
        'hypotheses:\n    - {id: H1, claim: "the method for size $params.size beats the baseline"',
        'hypotheses:\n    - {id: H1, claim: "the method for size $nope.size beats the baseline"',
        [("L007", "claim:", 1, "'nope' is not a reference root")],
        id="a-hypothesis-claim-is-checked",
    ),
]


@pytest.mark.parametrize("old,new,expected", L007_CASES)
def test_the_dollar_grammar_and_its_placement_are_l007(tmp_path, old, new, expected):
    text = edit(old, new)
    if expected:
        expect(tmp_path, text, expected)
    else:
        load(tmp_path, text)


# --- L008 --------------------------------------------------------------------------------------------------------------------

L008_CASES = [
    pytest.param(
        "depends_on: [profile]",
        "depends_on: [nope]",
        [("L008", "nope", 1, "not a step of this cookbook")],
        id="depends_on-names-no-step",
    ),
    pytest.param(
        "{name: choice, from: pick.choice}]\n    outputs: [{name: choice_final",
        "{name: choice, from: nope.choice}]\n    outputs: [{name: choice_final",
        [("L008", "from: nope.choice", 1, "which is not a step")],
        id="from-names-no-step",
    ),
    pytest.param(
        "{name: choice, from: pick.choice}]\n    outputs: [{name: choice_final",
        "{name: choice, from: pick.nope}]\n    outputs: [{name: choice_final",
        [("L008", "from: pick.nope", 1, "has no output 'nope'")],
        id="from-names-no-output",
    ),
    pytest.param(
        "inputs: [{name: events}, {name: choice",
        "inputs: [{name: nope}, {name: choice",
        [("L008", "{name: nope}", 1, "not a `requires` name")],
        id="an-input-without-from-that-is-no-requires-name",
    ),
    pytest.param(
        "choice: $steps.pick.choice}",
        "choice: $steps.nope.choice}",
        [("L008", "choice: $steps.nope", 1, "'nope' is not a step")],
        id="a-steps-reference-to-no-step",
    ),
    pytest.param(
        "choice: $steps.pick.choice}",
        "choice: $steps.pick.nope}",
        [("L008", "choice: $steps.pick.nope", 1, "names no output of step 'pick'")],
        id="a-steps-reference-to-no-output",
    ),
    pytest.param(
        "choice: $steps.pick.choice}",
        "choice: $steps.pick}",
        [("L008", "choice: $steps.pick}", 1, "names no output")],
        id="a-steps-reference-without-an-output",
    ),
    pytest.param(
        "choice: $steps.pick.choice}", "choice: $steps.pick.choice.deep.er}", [], id="a-steps-reference-may-go-past-the-output"
    ),
    pytest.param(
        "dataset: $inputs.events",
        "dataset: $inputs.nope",
        [("L008", "dataset: $inputs", 1, "not a `requires` name")],
        id="an-inputs-reference-to-no-requires-name",
    ),
    pytest.param(
        "dataset: $inputs.events",
        "dataset: $inputs.events.rows",
        [("L008", "dataset: $inputs", 1, "takes a name and no path")],
        id="an-inputs-reference-takes-no-path",
    ),
    pytest.param(
        "window: 3 * $params.size",
        "window: 3 * $params.nope",
        [("L008", "window", 1, "`$params.nope` is not a param")],
        id="arithmetic-over-an-undeclared-param",
    ),
    pytest.param(
        'note: "label=$params.label"',
        'note: "label=$params.nope"',
        [("L008", "note", 1, "`$params.nope` is not a param")],
        id="interpolation-of-an-undeclared-param",
    ),
    pytest.param(
        "horizon: $params.size,",
        "horizon: $params.nope,",
        [("L008", "horizon", 1, "'nope' is not a param")],
        id="a-params-reference-to-no-param",
    ),
    pytest.param(
        "horizon: $params.size,",
        "horizon: $params.size.deep,",
        [("L008", "horizon", 1, "takes a name and no path")],
        id="a-params-reference-takes-no-path",
    ),
    pytest.param(
        "primary_metric: $params.label",
        "primary_metric: $params.nope",
        [("L008", "primary_metric", 1, "'nope' is not a param")],
        id="a-preregistration-reference-to-no-param",
    ),
    pytest.param(
        "family: $steps.pick.choice.selected",
        "family: $steps.nope.choice.selected",
        [("L008", "family", 1, "'nope' is not a step")],
        id="a-preregistration-reference-to-no-step",
    ),
    pytest.param(
        "{name: summary, kind: report.md, deliverable: true}",
        "{name: ghost, kind: report.md, deliverable: true}",
        [("L008", "{name: ghost", 1, "output by no step")],
        id="a-produces-entry-no-step-outputs",
    ),
    pytest.param(
        "  pick: {p50_s: 1, p90_s: 2}",
        "  ghost: {p50_s: 1, p90_s: 2}",
        [("L008", "ghost", 1, "not a step")],
        id="an-eta_priors-key-that-is-no-step",
    ),
    pytest.param(
        "tool: profiler.profile",
        "tool: profiler.other",
        [("L008", "n_rows: $profile", 1, "has 0")],
        id="a-profile-reference-without-a-profiler-step",
    ),
    pytest.param(
        "outputs: [{name: profile, kind: profile.json, schema: data_profile.v1}]",
        "outputs: [{name: profile, kind: result.json}]",
        [("L008", "n_rows: $profile", 1, "exactly one output of kind profile.json")],
        id="a-profiler-step-without-a-profile-output",
    ),
    pytest.param(
        "fields: [label]",
        "fields: [label, free_text]",
        [("L008", "fields:", 1, "not both")],
        id="a-question-asking-a-param-and-a-run-time-answer",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "steps.nope.choice.tie == true"',
        [("L008", 'when: "steps.nope', 1, "'nope' is not a step")],
        id="a-when-path-to-no-step",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "steps.pick.nope == true"',
        [("L008", 'when: "steps.pick.nope', 1, "names no output")],
        id="a-when-path-to-no-output",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        'when: "inputs.nope exists"',
        [("L008", 'when: "inputs.nope', 1, "not a `requires` name")],
        id="a-when-path-to-no-requires-name",
    ),
    pytest.param(
        'when: "$steps.pick.choice.tie == true"',
        "when: \"inputs.events.kind == 'x'\"",
        [],
        id="a-when-path-may-go-past-an-inputs-name",
    ),
    pytest.param('when: "$steps.pick.choice.tie == true"', 'when: "profile.n_rows > 1"', [], id="a-when-path-on-the-profile"),
    pytest.param(
        "tool: profiler.profile",
        "tool: profiler.other\n    x_unused: 1",
        [("L004", "x_unused", 1, "Extra inputs are not permitted")],
        id="the-model-comes-before-the-graph",
    ),
]


@pytest.mark.parametrize("old,new,expected", L008_CASES)
def test_the_graph_inside_a_cookbook_is_l008(tmp_path, old, new, expected):
    text = edit(old, new)
    if expected:
        expect(tmp_path, text, expected)
    else:
        load(tmp_path, text)


def test_two_profiler_steps_make_a_profile_reference_l008(tmp_path):
    second = (
        "  - id: profile_again\n    kind: tool\n    tool: profiler.profile\n    outputs: [{name: profile2, kind: profile.json}]\n"
    )
    text = edit("  - id: pick\n", second + "  - id: pick\n")
    text = edit("### `pick`\n", "### `profile_again`\n\nAgain.\n\n### `pick`\n", text)
    expect(tmp_path, text, [("L008", "n_rows: $profile", 1, "has 2")])


def test_a_profile_step_that_nothing_reads_needs_no_profile_reference(tmp_path):
    text = edit("tool: profiler.profile", "tool: profiler.other")
    text = edit("profile: {n_rows: $profile.n_rows}", "profile: {n_rows: 5}", text)
    assert load(tmp_path, text).spec.steps[1].tool == "profiler.other"


# --- L009 --------------------------------------------------------------------------------------------------------------------

L009_CASES = [
    pytest.param(
        "eta_prior: {p50_s: 20, p90_s: 60}",
        "eta_prior: {p50_s: 20, p90_s: 10}",
        [("L009", "eta_prior: {p50_s: 20, p90_s: 10}", 1, "p90_s")],
        id="a-step-prior-with-p90-below-p50",
    ),
    pytest.param(
        "eta_prior: {p50_s: 0, p90_s: 0}",
        "eta_prior: {p50_s: 0, p90_s: 3}",
        [("L009", "eta_prior", 1, "p90_s")],
        id="a-step-prior-with-p50-zero-and-p90-above-0",
    ),
    pytest.param(
        "  report: {p50_s: 30, p90_s: 90}",
        "  report: {p50_s: 30, p90_s: 5}",
        [("L009", "report: {p50_s: 30, p90_s: 5}", 1, "p90_s")],
        id="a-cookbook-prior-with-p90-below-p50",
    ),
    pytest.param("  report: {p50_s: 30, p90_s: 90}", "  report: {p50_s: 0, p90_s: 0}", [], id="p50-and-p90-zero-is-fine"),
    pytest.param("  report: {p50_s: 30, p90_s: 90}", "  report: {p50_s: 30, p90_s: 30}", [], id="p50-equal-to-p90-is-fine"),
]


@pytest.mark.parametrize("old,new,expected", L009_CASES)
def test_an_eta_prior_must_be_ordered_l009(tmp_path, old, new, expected):
    text = edit(old, new)
    if expected:
        expect(tmp_path, text, expected)
    else:
        load(tmp_path, text)


# --- L012 and the sections ---------------------------------------------------------------------------------------------------


def test_a_step_without_a_heading_is_l012_at_the_step(tmp_path):
    expect(tmp_path, edit("### `report`", "### Report"), [("L012", "id: report", 1, "no `### ` heading naming it as `report`")])


def test_a_tab_after_the_hashes_makes_no_heading(tmp_path):
    tabbed = edit("### `report`", "###\t`report`")
    expect(tmp_path, tabbed, [("L012", "id: report", 1, "no `### ` heading naming it as `report`")])


def test_a_step_named_by_two_headings_is_l012_at_the_second_heading_and_a_heading_may_name_two_steps(tmp_path):
    text = edit("## Pitfalls", "### `report` again\n\nMore.\n\n## Pitfalls")
    first, second = (where(text, "### `report`", n) for n in (1, 2))
    expect(tmp_path, text, [("L012", "### `report` again", 1, f"named by more than one heading (first at line {first[0]})")])
    assert second == where(text, "### `report` again")
    both = edit("### `resolve`\n", "### `pick` and `resolve`\n", edit("### `pick`\n", "### `pick`\n"))
    both = both.replace("### `pick`\n\nLook up", "Look up", 1)
    loaded = load(tmp_path / "both", both)
    assert loaded.sections["pick"] == loaded.sections["resolve"] and loaded.sections["pick"].startswith(
        "### `pick` and `resolve`"
    )


def test_a_missing_procedure_section_leaves_every_step_without_a_heading(tmp_path):
    issues = issues_of(tmp_path, edit("## Procedure", "## Steps"))
    assert [i.code for i in issues] == ["L012"] * 6 and len({(i.line, i.column) for i in issues}) == 6


def test_headings_count_only_under_procedure_and_only_outside_code_fences(tmp_path):
    outside = edit("### `report`\n", "### Report\n")
    outside = edit("## Pitfalls", "## Notes\n\n### `report` is described here\n\n## Pitfalls", outside)
    expect(tmp_path, outside, [("L012", "id: report", 1, "no `### ` heading")])
    fenced = edit(
        "Write the summary.\n", "```\n### `ghost`\n## Pitfalls\n```\n\n~~~~\n#### x\n### `report`\n~~~~\nWrite the summary.\n"
    )
    loaded = load(tmp_path / "fenced", fenced)
    assert loaded.sections["report"].endswith("~~~~\nWrite the summary.")
    assert "### `ghost`" in loaded.sections["report"] and "## Pitfalls" in loaded.sections["report"]


def test_a_section_runs_to_the_next_heading_of_level_3_or_less(tmp_path):
    loaded = load(tmp_path, edit("A small cookbook", "A small cookbook\n\n#### deeper\n\n##### deepest"))
    assert loaded.sections["resolve"].endswith("A level-4 heading stays inside the step's section.")
    nested = edit(
        "Analyse in careful mode only.\n", "Analyse in careful mode only.\n\n#### Detail\n\nMore.\n\n### Other\n\ntext\n"
    )
    loaded = load(tmp_path / "nested", nested)
    assert loaded.sections["analyse"] == "### `analyse`\n\nAnalyse in careful mode only.\n\n#### Detail\n\nMore."
    assert loaded.sections["report"].startswith("### `report`")


def test_a_heading_of_a_later_procedure_section_and_trailing_spaces_in_the_heading_are_fine(tmp_path):
    text = edit("### `report`\n", "### `report`   \n")
    assert load(tmp_path, text).sections["report"].startswith("### `report`   \n")


# --- the cookbook's own shipped exemplars ------------------------------------------------------------------------------------

SHIPPED_COOKBOOKS = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "cookbooks").glob("*/*.md"))

# What the loader reports on the exemplars as shipped at the M3a freeze; the content track fixes these (contract section 12).
# A fixed exemplar reports fewer of them, never a new one.
PREDICTED_SHIPPED_ISSUES = [
    ("L007", "'diagnostics' is not a reference root"),
    ("L008", "`produces` 'backtest' is output by no step"),
]


@pytest.mark.parametrize("rel", SHIPPED_COOKBOOKS)
def test_a_shipped_cookbook_loads_or_reports_only_the_issues_the_contract_predicts(rel):
    try:
        loaded = load_cookbook(ROOT / rel, root=ROOT)
    except ContentError as error:
        for issue in error.issues:
            assert any(issue.code == code and fragment in issue.message for code, fragment in PREDICTED_SHIPPED_ISSUES), issue
        assert rel == "cookbooks/ts/forecast_univariate.md"
    else:
        assert loaded.path == rel and set(loaded.sections) == {s.id for s in loaded.spec.steps}


# --- 2.6 and 2.8 skill packs -------------------------------------------------------------------------------------------------

PACK = "demo.picking"
PACK_DIR = f"skills/{PACK}"
SKILL = lf(BASIC / PACK_DIR / "SKILL.md")
CHECKS = lf(BASIC / PACK_DIR / "checks" / "checks.yaml")
TEMPLATE = lf(BASIC / PACK_DIR / "templates" / "pick_result.schema.json")
PICK = lf(BASIC / PACK_DIR / "tables" / "pick.csv")
DESCRIPTION_LINE = next(line for line in SKILL.split("\n") if line.startswith("description:")) + "\n"
PROVIDES_BLOCK = SKILL[SKILL.index("provides:\n") : SKILL.index("loads_for:")]
COVERED = [
    "SKILL.md",
    "checks/checks.yaml",
    "checks/demo.py",
    "rubrics/pick.v1.md",
    "tables/pick.csv",
    "tables/pick.golden.json",
    "templates/pick_result.schema.json",
]


def make_root(tmp_path: Path, changes: dict[str, str | bytes | None] | None = None) -> Path:
    """A copy of the basic content root. Each pack-relative file in `changes` is replaced or added, or removed when it is None."""
    root = tmp_path / "root"
    shutil.copytree(BASIC, root)
    for name, content in (changes or {}).items():
        if content is None:
            (root / PACK_DIR / name).unlink()
        else:
            put(root / PACK_DIR / name, content)
    return root


def the_pack(root: Path):
    return load_pack(root / PACK_DIR, root=root)


def pack_issues(root: Path) -> list[ContentIssue]:
    with pytest.raises(ContentError) as error:
        the_pack(root)
    return list(error.value.issues)


def position(text: str | None, at) -> tuple[int | None, int | None]:
    """None: no position. An int: a line. (line, column): as given. A str or (str, nth): where that needle starts in `text`."""
    if at is None:
        return None, None
    if isinstance(at, int):
        return at, None
    if isinstance(at, tuple) and isinstance(at[0], int):
        return at
    return where(text, *((at,) if isinstance(at, str) else at))


def expect_pack(tmp_path: Path, changes: dict[str, str | bytes | None], expected: list[tuple[str, str, object, str]]) -> None:
    """`expected` holds (code, file, at, message fragment), `file` relative to the pack ("" is the pack itself). The pack reports
    exactly these issues, each where `at` says (see `position`) in the changed text of its file."""
    root = make_root(tmp_path, changes)
    issues = pack_issues(root)
    want = []
    for code, file, at, fragment in expected:
        path = f"{PACK_DIR}/{file}" if file else PACK_DIR
        text = changes[file] if file in changes else (lf(root / path) if file else None)
        want.append((code, path, *position(text, at), fragment))
    assert sorted((i.code, i.path, i.line or 0, i.column or 0) for i in issues) == sorted(
        (c, p, ln or 0, col or 0) for c, p, ln, col, _ in want
    ), issues
    for code, path, line, column, fragment in want:
        assert any(
            i.code == code and i.path == path and (i.line, i.column) == (line, column) and fragment in i.message for i in issues
        ), (want, issues)


def pack_digest(root: Path, extra: dict[str, bytes] | None = None) -> str:
    """The pack digest as the contract words it, from the LF text of the covered fixture files and `extra` files as bytes."""
    files = {name: lf(root / PACK_DIR / name).encode() for name in COVERED} | (extra or {})
    return digest({"files": [[name, hashlib.sha256(files[name]).hexdigest()] for name in sorted(files)]})


def test_the_good_pack_loads_with_every_field_of_the_contract(tmp_path):
    root = make_root(tmp_path)
    pack = the_pack(root)
    spec = pack.spec
    assert (spec.name, spec.version, spec.desk, spec.applies_when) == (
        PACK,
        "1.0.0",
        "analyst.statistics",
        "profile.n_rows >= 10",
    )
    assert spec.loads_for == ("demo.pick_method",) and spec.description.startswith("A tiny pack")
    assert spec.provides == Provides(
        tables=("tables/pick.csv",),
        checks=("checks/checks.yaml",),
        rubrics=("rubrics/pick.v1.md",),
        templates=("templates/pick_result.schema.json",),
    )
    assert (pack.path, pack.tables, pack.schema_ids) == (PACK_DIR, ("pick.csv",), ("pick_result.v1",))
    assert pack.rubrics == (f"{PACK_DIR}/rubrics/pick.v1.md",)
    cite = "test fixture (M5a 6.2)"
    assert pack.checks == (
        CheckInfo(id="demo.check_one", pack=PACK, on_fail_default="gate", blocking_default=True,
                  entry={"entry": "demo:check_one", "binds": {"x": "$artifact.analysis.x"}, "on_fail_default": "gate",
                         "citation": cite}),
        CheckInfo(id="demo.check_three", pack=PACK, entry={"entry": "demo:check_three", "citation": cite}),
        CheckInfo(id="demo.check_two", pack=PACK, on_fail_default="warn", blocking_default=False,
                  entry={"entry": "demo:check_two", "on_fail_default": "warn", "blocking_default": False, "citation": cite}),
    )
    assert pack.digest == pack_digest(root)


def test_the_yes_no_on_off_words_stay_strings_in_skill_md(tmp_path):
    text = edit("desk: analyst.statistics", "desk: yes", SKILL).replace(
        "loads_for: [demo.pick_method]", "loads_for: [on, off, no]"
    )
    spec = the_pack(make_root(tmp_path, {"SKILL.md": text})).spec
    assert (spec.desk, spec.loads_for) == ("yes", ("on", "off", "no"))


# --- the pack digest ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", COVERED)
def test_the_pack_digest_changes_with_any_byte_of_a_covered_file(tmp_path, name):
    base = the_pack(make_root(tmp_path / "a")).digest
    changed = the_pack(make_root(tmp_path / "b", {name: lf(BASIC / PACK_DIR / name) + " "})).digest
    assert changed != base


def test_a_pack_with_crlf_line_ends_is_the_same_pack(tmp_path):
    crlf = {name: lf(BASIC / PACK_DIR / name).replace("\n", "\r\n").encode() for name in COVERED}
    crlf_root = make_root(tmp_path / "crlf", crlf)
    assert all(b"\r\n" in (crlf_root / PACK_DIR / name).read_bytes() for name in COVERED)
    assert the_pack(crlf_root) == the_pack(make_root(tmp_path / "lf"))


SKIPPED = [
    "tables/__pycache__/pick.cpython-312.pyc",
    "tables/__pycache__/helper.py",
    "checks/a.pyc",
    "checks/b.pyo",
    "tables/.DS_Store",
    "templates/.hidden/y.txt",
    "rubrics/.draft.md",
    "checks/__pycache__/my file.pyc",
    "checks/.cache/a b.txt",
]
NOT_COVERED = ["README.md", "docs/notes.md", "tests/test_x.py", "goldens/g.json", "other/x.csv"]
COUNTED = [
    "checks/new_check.py",
    "templates/sub/deeper.txt",
    "rubrics/extra.md",
    "tables/notes.txt",
    "templates/logo.png",
    "checks/sub/x/y.py",
]


def test_the_digest_skips_pycache_dot_paths_and_pyc_files_and_covers_only_the_four_directories(tmp_path):
    base = the_pack(make_root(tmp_path / "a"))
    other = the_pack(make_root(tmp_path / "b", {name: b"x = 1\r\n" for name in SKIPPED + NOT_COVERED}))
    assert other == base


@pytest.mark.parametrize("name", COUNTED)
def test_the_digest_counts_every_other_regular_file_under_the_four_directories_recursively(tmp_path, name):
    base = the_pack(make_root(tmp_path / "a")).digest
    root = make_root(tmp_path / "b", {name: b"x = 1\n"})
    assert the_pack(root).digest != base and the_pack(root).digest == pack_digest(root, {name: b"x = 1\n"})


def test_the_digest_orders_paths_by_code_point(tmp_path):
    extra = {"templates/B.txt": b"upper\n", "templates/a.txt": b"lower\n", "templates/_u.txt": b"under\n"}
    root = make_root(tmp_path, extra)
    assert the_pack(root).digest == pack_digest(root, extra)
    assert sorted(["templates/a.txt", "templates/B.txt", "templates/_u.txt"]) == [
        "templates/B.txt",
        "templates/_u.txt",
        "templates/a.txt",
    ]


TEXT_SUFFIXES = [
    ".csv",
    ".json",
    ".md",
    ".mustache",
    ".py",
    ".r",
    ".rmd",
    ".sql",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
    ".TXT",
    ".Md",
    ".R",
]
RAW_SUFFIXES = [".bin", ".png", ".parquet", ".pkl", ".sh", ".tsv", ""]


@pytest.mark.parametrize("suffix", [*TEXT_SUFFIXES, *RAW_SUFFIXES])
def test_a_text_file_is_hashed_as_normalised_text_and_any_other_file_as_raw_bytes(tmp_path, suffix):
    name = f"templates/blob{suffix}"
    crlf = the_pack(make_root(tmp_path / "a", {name: b"one\r\ntwo\r\n"})).digest
    lf_ = the_pack(make_root(tmp_path / "b", {name: b"one\ntwo\n"})).digest
    assert (crlf == lf_) == (suffix in TEXT_SUFFIXES)


BAD_FILES = [
    pytest.param("templates/notes.txt", b"ok\nbad \xff here\n", (2, 5), "not valid UTF-8", id="bad-utf8-in-a-text-file"),
    pytest.param("rubrics/pick.v1.md", b"\xef\xbb\xbf# Rubric\n", (1, 1), "byte order mark", id="a-bom-in-a-rubric"),
    pytest.param("checks/helper.py", b"a = 1\rb = 2\n", (1, 6), "carriage return", id="a-lone-cr-in-a-check"),
    pytest.param("SKILL.md", b"\xef\xbb\xbf" + SKILL.encode(), (1, 1), "byte order mark", id="a-bom-in-skill-md"),
    pytest.param(
        "checks/checks.yaml",
        CHECKS.replace("gate", "g\xe4te").encode("latin-1"),
        (5, 21),
        "not valid UTF-8",
        id="latin1-in-checks-yaml",
    ),
]


@pytest.mark.parametrize("name,data,at,fragment", BAD_FILES)
def test_a_covered_text_file_that_is_not_clean_utf8_is_l001_once(tmp_path, name, data, at, fragment):
    expect_pack(tmp_path, {name: data}, [("L001", name, at, fragment)])


def test_a_binary_file_needs_no_valid_utf8(tmp_path):
    root = make_root(tmp_path, {"templates/data.bin": b"\xff\xfe\x00\x01"})
    assert the_pack(root).digest == pack_digest(root, {"templates/data.bin": b"\xff\xfe\x00\x01"})


@pytest.mark.parametrize(
    "name",
    [
        "templates/my file.txt",
        "templates/café.txt",
        "tables/pick (copy).csv",
        "checks/a+b.py",
        "rubrics/x@y.md",
        "templates/a;b.txt",
        "checks/日本.py",
    ],
)
def test_a_covered_path_outside_the_safe_characters_is_l005(tmp_path, name):
    expect_pack(tmp_path, {name: b"x"}, [("L005", name, None, "may use only")])


def test_symbolic_links_are_l005(tmp_path, monkeypatch):
    root = make_root(tmp_path)
    real = Path.is_symlink
    for link, also in (("tables/pick.csv", True), ("tables", True), ("SKILL.md", False)):
        monkeypatch.setattr(Path, "is_symlink", lambda self, link=link: self == root / PACK_DIR / link or real(self))
        issues = pack_issues(root)
        assert [(i.code, i.path) for i in issues if "symbolic links are not allowed" in i.message] == [
            ("L005", f"{PACK_DIR}/{link}")
        ]
        assert len(issues) == (2 if also else 1), issues  # the table that is no longer read is not in `provides` either
    for link in (PACK_DIR, "skills"):
        monkeypatch.setattr(Path, "is_symlink", lambda self, link=link: self == root / link or real(self))
        with pytest.raises(ContentError) as error:
            the_pack(root)
        assert (
            only(error).code == "L005"
            and only(error).path == PACK_DIR
            and "symbolic links are not allowed" in only(error).message
        )
    monkeypatch.undo()
    assert the_pack(root).spec.name == PACK


# --- SKILL.md ----------------------------------------------------------------------------------------------------------------

SKILL_ERRORS = [
    pytest.param(
        "desk: analyst.statistics\n",
        "desk: analyst.statistics\ndesk: analyst.ml\n",
        [("L003", "desk: analyst.ml", 1, "duplicate key 'desk'")],
        id="L003-a-duplicate-key",
    ),
    pytest.param(
        "  tables: [tables/pick.csv]", "\ttables: [tables/pick.csv]", [("L002", "\ttables", 1, "YAML syntax")], id="L002-a-tab"
    ),
    pytest.param(
        "name: demo.picking\n",
        "",
        [("L004", "version: 1.0.0", 1, "name: Field required")],
        id="a-missing-field-is-at-the-first-key",
    ),
    pytest.param(
        "version: 1.0.0", "version: 1.0", [("L004", "version: 1.0\n", 1, "valid string")], id="a-version-that-is-a-float"
    ),
    pytest.param(
        "version: 1.0.0", 'version: "1.0"', [("L004", 'version: "1.0"', 1, "pattern")], id="a-version-that-is-not-semver"
    ),
    pytest.param(
        DESCRIPTION_LINE, "description: 5\n", [("L004", "description: 5", 1, "valid string")], id="a-description-that-is-a-number"
    ),
    pytest.param(
        "desk: analyst.statistics\n",
        "desk: analyst.statistics\nowner: me\n",
        [("L004", "owner: me", 1, "Extra inputs are not permitted")],
        id="an-unknown-field",
    ),
    pytest.param(PROVIDES_BLOCK, "", [("L004", "name: demo.picking", 1, "provides: Field required")], id="no-provides"),
    pytest.param(PROVIDES_BLOCK, "provides: [tables]\n", [("L004", "provides:", 1, "valid dictionary")], id="provides-is-a-list"),
    pytest.param(
        "tables: [tables/pick.csv]",
        "tables: tables/pick.csv",
        [("L004", "tables: tables/pick.csv", 1, "valid tuple")],
        id="provides-tables-is-a-string",
    ),
    pytest.param(
        "  checks: [checks/checks.yaml]\n",
        "  checks: [checks/checks.yaml]\n  scripts: []\n",
        [("L004", "scripts", 1, "Extra inputs")],
        id="an-unknown-provides-key",
    ),
    pytest.param(
        "loads_for: [demo.pick_method]",
        "loads_for: demo.pick_method",
        [("L004", "loads_for: demo.pick_method", 1, "valid tuple")],
        id="loads_for-is-a-string",
    ),
    pytest.param("desk: analyst.statistics", "desk: 5", [("L004", "desk: 5", 1, "valid string")], id="a-desk-that-is-a-number"),
    pytest.param(
        'applies_when: "profile.n_rows >= 10"',
        "applies_when: 5",
        [("L004", "applies_when: 5", 1, "valid string")],
        id="applies_when-is-a-number",
    ),
    pytest.param(
        "name: demo.picking",
        "name: Demo.Picking",
        [("L004", "name: Demo.Picking", 1, "pattern")],
        id="a-name-outside-the-pattern",
    ),
    pytest.param(
        "name: demo.picking",
        "name: demo.other",
        [("L005", "name: demo.other", 1, "directory 'demo.picking'")],
        id="L005-a-name-that-is-not-the-directory",
    ),
    pytest.param(
        "tables: [tables/pick.csv]",
        "tables: [tables/gone.csv]",
        [("L005", "tables/gone.csv", 1, "not a file of this pack")],
        id="L005-a-provided-file-that-does-not-exist",
    ),
    pytest.param(
        "  rubrics: [rubrics/pick.v1.md]",
        "  rubrics: [rubrics/pick.v1.md, rubrics/gone.md]",
        [("L005", "rubrics/gone.md", 1, "not a file of this pack")],
        id="L005-the-second-entry-of-a-list",
    ),
    pytest.param(
        'applies_when: "profile.n_rows >= 10"',
        'applies_when: "profile.n_rows >="',
        [("L006", "applies_when", 1, "at character")],
        id="L006-a-condition-that-does-not-parse",
    ),
    pytest.param(
        'applies_when: "profile.n_rows >= 10"',
        'applies_when: "bogus.n_rows >= 10"',
        [("L006", "applies_when", 1, "bogus.n_rows")],
        id="L006-a-root-outside-ROOTS",
    ),
]


@pytest.mark.parametrize("old,new,expected", SKILL_ERRORS)
def test_skill_md_problems_are_reported_where_they_stand(tmp_path, old, new, expected):
    expect_pack(
        tmp_path,
        {"SKILL.md": edit(old, new, SKILL)},
        [(code, "SKILL.md", (needle, nth), fragment) for code, needle, nth, fragment in expected],
    )


@pytest.mark.parametrize(
    "text,fragment",
    [
        (SKILL.split("\n", 1)[1], "starts with a `---` line"),
        ("\n" + SKILL, "starts with a `---` line"),
        (" " + SKILL, "starts with a `---` line"),
        (SKILL.replace('"profile.n_rows >= 10"\n---\n', '"profile.n_rows >= 10"\n'), "never closed"),
    ],
)
def test_skill_md_must_open_and_close_its_front_matter_with_fence_lines(tmp_path, text, fragment):
    expect_pack(tmp_path, {"SKILL.md": text}, [("L005", "SKILL.md", (1, 1), fragment)])


def test_an_empty_front_matter_is_l004_at_its_first_line(tmp_path):
    expect_pack(tmp_path, {"SKILL.md": "---\n---\n"}, [("L004", "SKILL.md", (2, 1), "document is empty")])


@pytest.mark.parametrize(
    "entry",
    [
        "../tables/pick.csv",
        "/tables/pick.csv",
        "tables//pick.csv",
        "tables/./pick.csv",
        "tables\\pick.csv",
        "tables/pick.csv/",
        "~/pick.csv",
        "-pick.csv",
    ],
)
def test_a_provided_path_must_be_a_pack_relative_posix_path(tmp_path, entry):
    text = edit("tables: [tables/pick.csv]", f"tables: [{entry}]", SKILL)
    expect_pack(tmp_path, {"SKILL.md": text}, [("L005", "SKILL.md", entry, "pack-relative POSIX path")])


def test_a_provided_file_must_be_one_the_digest_covers(tmp_path):
    changes = {
        "README.md": "x\n",
        "checks/__pycache__/a.pyc": b"x",
        "SKILL.md": edit("checks: [checks/checks.yaml]", "checks: [README.md]", SKILL),
    }
    expect_pack(tmp_path, changes, [("L005", "SKILL.md", "README.md", "not a file of this pack")])
    changes["SKILL.md"] = edit("checks: [checks/checks.yaml]", "checks: [checks/__pycache__/a.pyc]", SKILL)
    expect_pack(tmp_path / "b", changes, [("L005", "SKILL.md", "checks/__pycache__/a.pyc", "not a file of this pack")])
    changes["SKILL.md"] = edit("checks: [checks/checks.yaml]", "checks: [SKILL.md, tables/pick.golden.json]", SKILL)
    assert the_pack(make_root(tmp_path / "c", changes)).spec.provides.checks == ("SKILL.md", "tables/pick.golden.json")


def test_applies_when_may_read_every_root(tmp_path):
    roots = " and ".join(f"{root}.x exists" for root in ROOTS)
    text = edit('applies_when: "profile.n_rows >= 10"', f'applies_when: "{roots}"', SKILL)
    assert the_pack(make_root(tmp_path, {"SKILL.md": text})).spec.applies_when == roots


def test_a_pack_without_skill_md_is_l005_at_the_pack(tmp_path):
    expect_pack(tmp_path, {"SKILL.md": None}, [("L005", "", None, "SKILL.md")])


def test_a_pack_directory_must_be_skills_area_dot_name(tmp_path):
    root = make_root(tmp_path)
    for name in ("Demo.other", "demo", "_shared", "demo.pick.ing", "demo.9"):
        shutil.copytree(root / PACK_DIR, root / "skills" / name)
        with pytest.raises(ContentError) as error:
            load_pack(root / "skills" / name, root=root)
        assert (only(error).code, only(error).path) == ("L005", f"skills/{name}") and "lives at skills/" in only(error).message
    with pytest.raises(ContentError) as error:
        load_pack(root / "cookbooks" / "demo", root=root)
    assert only(error).code == "L005"
    with pytest.raises(ContentError) as error:
        load_pack(tmp_path / "elsewhere", root=root)
    assert only(error).code == "L005" and "not under the content root" in only(error).message


def test_a_missing_pack_directory_is_an_os_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_pack(make_root(tmp_path) / "skills" / "demo.gone", root=tmp_path / "root")


def test_a_pack_whose_name_is_not_its_directory_is_l005_wherever_the_directory_is(tmp_path):
    root = make_root(tmp_path)
    shutil.copytree(root / PACK_DIR, root / "skills" / "demo.other")
    with pytest.raises(ContentError) as error:
        load_pack(root / "skills" / "demo.other", root=root)
    assert [(i.code, i.path, i.line, i.column) for i in error.value.issues] == [
        ("L005", "skills/demo.other/SKILL.md", *where(SKILL, "name: demo.picking"))
    ]


# --- checks/checks.yaml (L014) -----------------------------------------------------------------------------------------------

CHECK_ERRORS = [
    pytest.param(
        "demo.check_one:", "Demo.check_one:", [("L014", "Demo.check_one:", 1, "is not a check id")], id="an-uppercase-id"
    ),
    pytest.param(
        "demo.check_one:", "demo.check_one.x:", [("L014", "demo.check_one.x:", 1, "is not a check id")], id="an-id-with-two-dots"
    ),
    pytest.param("demo.check_two:\n", "demo:\n", [("L014", "demo:\n", 1, "is not a check id")], id="an-id-without-a-dot"),
    pytest.param(
        "demo.check_two:", "'demo.check two':", [("L014", "'demo.check two':", 1, "is not a check id")], id="an-id-with-a-space"
    ),
    pytest.param(
        "demo.check_one:",
        "9demo.check_one:",
        [("L014", "9demo.check_one:", 1, "is not a check id")],
        id="an-id-starting-with-a-digit",
    ),
    pytest.param(
        "on_fail_default: gate",
        "on_fail_default: skip",
        [("L014", "on_fail_default: skip", 1, "retry, gate, abort, warn")],
        id="an-on_fail_default-outside-the-list",
    ),
    pytest.param(
        "on_fail_default: gate",
        "on_fail_default: Gate",
        [("L014", "on_fail_default: Gate", 1, "on_fail_default")],
        id="Gate-is-not-gate",
    ),
    pytest.param(
        "on_fail_default: gate",
        "on_fail_default: [gate]",
        [("L014", "on_fail_default: [gate]", 1, "on_fail_default")],
        id="an-on_fail_default-list",
    ),
    pytest.param(
        "on_fail_default: gate",
        "on_fail_default: null",
        [("L014", "on_fail_default: null", 1, "on_fail_default")],
        id="a-null-on_fail_default",
    ),
    pytest.param(
        "on_fail_default: gate",
        "on_fail_default: degrade",
        [("L014", "on_fail_default: degrade", 1, "on_fail_default")],
        id="degrade-is-an-OnFail-but-not-a-check-default",
    ),
    pytest.param(
        "blocking_default: true",
        "blocking_default: yes",
        [("L014", "blocking_default: yes", 1, "must be a boolean")],
        id="yes-is-not-a-bool",
    ),
    pytest.param(
        "blocking_default: true",
        'blocking_default: "true"',
        [("L014", 'blocking_default: "true"', 1, "blocking_default")],
        id="a-quoted-true",
    ),
    pytest.param(
        "blocking_default: true",
        "blocking_default: 1",
        [("L014", "blocking_default: 1", 1, "blocking_default")],
        id="1-is-not-a-bool",
    ),
    pytest.param(
        "blocking_default: true",
        "blocking_default: null",
        [("L014", "blocking_default: null", 1, "blocking_default")],
        id="a-null-blocking_default",
    ),
    pytest.param(
        'demo.check_three:\n  entry: demo:check_three\n  citation: "test fixture (M5a 6.2)"\n',
        "demo.check_three: 5\n",
        [("L014", "demo.check_three: 5", 1, "must be a mapping")],
        id="an-entry-that-is-a-number",
    ),
    pytest.param(
        'demo.check_three:\n  entry: demo:check_three\n  citation: "test fixture (M5a 6.2)"\n',
        "demo.check_three:\n",
        [("L014", "demo.check_three:", 1, "must be a mapping")],
        id="an-entry-with-no-value",
    ),
    pytest.param(
        'demo.check_three:\n  entry: demo:check_three\n  citation: "test fixture (M5a 6.2)"\n',
        "demo.check_three: [entry]\n",
        [("L014", "demo.check_three:", 1, "must be a mapping")],
        id="an-entry-that-is-a-list",
    ),
    pytest.param("demo.check_one:", "demo.check_one: &anchor", [("L003", "&anchor", 1, "anchor")], id="L003-an-anchor"),
    pytest.param(
        "demo.check_two:\n",
        "demo.check_one:\n",
        [("L003", "demo.check_one:", 2, "duplicate key 'demo.check_one'")],
        id="L003-the-same-id-twice",
    ),
    pytest.param(
        "  entry: demo:check_one\n", "\tentry: demo:check_one\n", [("L002", "\tentry", 1, "YAML syntax")], id="L002-a-tab"
    ),
]


@pytest.mark.parametrize("old,new,expected", CHECK_ERRORS)
def test_checks_yaml_problems_are_l014_where_they_stand(tmp_path, old, new, expected):
    text = edit(old, new, CHECKS)
    expect_pack(
        tmp_path,
        {"checks/checks.yaml": text},
        [(code, "checks/checks.yaml", (needle, nth), fragment) for code, needle, nth, fragment in expected],
    )


@pytest.mark.parametrize(
    "text,fragment",
    [
        ("- demo.check_one\n", "root must be a mapping"),
        ("just text\n", "root must be a mapping"),
        ("42\n", "root must be a mapping"),
        ("", "document is empty"),
        ("# only a comment\n", "document is empty"),
    ],
)
def test_a_checks_yaml_whose_root_is_not_a_mapping_is_l014_at_its_first_line(tmp_path, text, fragment):
    expect_pack(tmp_path, {"checks/checks.yaml": text}, [("L014", "checks/checks.yaml", (1, 1), fragment)])


def test_every_checks_yaml_problem_is_reported(tmp_path):
    text = (
        CHECKS.replace("demo.check_one:", "Bad.One:")
        .replace("on_fail_default: warn", "on_fail_default: nope")
        .replace("blocking_default: false", "blocking_default: 0")
    )
    expect_pack(
        tmp_path,
        {"checks/checks.yaml": text},
        [
            ("L014", "checks/checks.yaml", "Bad.One:", "is not a check id"),
            ("L014", "checks/checks.yaml", "on_fail_default: nope", "on_fail_default"),
            ("L014", "checks/checks.yaml", "blocking_default: 0", "blocking_default"),
        ],
    )


def test_checks_yaml_entries_follow_the_frozen_format(tmp_path):
    """M5a 6.2 and Revision 16's N2: a full entry loads; an unknown key, a binding outside BIND, a list `skip_when`, a missing
    `entry` and a missing `citation` are each L014 at their line (a missing field at the entry's key)."""
    text = (
        'a.one:\n  entry: demo:check_one\n  binds: {k: "$artifact.result.x", s: "$run.seed", d: "$dataset.rows"}\n'
        "  args: {alpha: 0.05, nested: [1, {b: 2}]}\n  on_fail_default: abort\n  blocking_default: false\n"
        "  kind: estimator\n  skip_when: 'artifact.result.n < 10'\n  citation: Someone 2020\n"
        "a1.b_2:\n  entry: demo:check_two\n  citation: Someone 2020\n"
    )
    checks = the_pack(make_root(tmp_path / "full", {"checks/checks.yaml": text})).checks
    assert [(c.id, c.pack, c.on_fail_default, c.blocking_default) for c in checks] == [
        ("a.one", PACK, "abort", False),
        ("a1.b_2", PACK, None, None),
    ]
    entry = checks[0].entry
    assert (entry.binds, entry.args, entry.kind, entry.skip_when) == (
        {"k": "$artifact.result.x", "s": "$run.seed", "d": "$dataset.rows"},
        {"alpha": 0.05, "nested": (1, {"b": 2})},
        "estimator",
        "artifact.result.n < 10",
    )
    assert (checks[1].entry.on_fail_default, checks[1].entry.blocking_default, checks[1].entry.kind) == ("retry", True, "check")
    bad = (
        "a.one:\n  entry: demo:check_one\n  binds: {k: v}\n  skip_when: ['a exists']\n  citation: Someone 2020\n"
        "  anything_else: [1, {b: 2}]\n"
        "a1.b_2:\n  on_fail_default: abort\n  citation: Someone 2020\nx.0:\n  entry: demo:check_two\n"
    )
    expect_pack(
        tmp_path / "bad",
        {"checks/checks.yaml": bad},
        [
            ("L014", "checks/checks.yaml", "k: v", "binds.k"),
            ("L014", "checks/checks.yaml", "skip_when:", "skip_when"),
            ("L014", "checks/checks.yaml", "anything_else:", "anything_else"),
            ("L014", "checks/checks.yaml", "a1.b_2:", "entry: Field required"),
            ("L014", "checks/checks.yaml", "x.0:", "citation: Field required"),
        ],
    )


def test_a_pack_without_checks_yaml_has_no_checks(tmp_path):
    text = edit("checks: [checks/checks.yaml]", "checks: []", SKILL)
    pack = the_pack(make_root(tmp_path, {"checks/checks.yaml": None, "SKILL.md": text}))
    assert pack.checks == ()


@pytest.mark.parametrize("value", ["retry", "gate", "abort", "warn"])
def test_the_four_on_fail_defaults_are_accepted(tmp_path, value):
    text = edit("on_fail_default: gate", f"on_fail_default: {value}", CHECKS)
    assert the_pack(make_root(tmp_path, {"checks/checks.yaml": text})).checks[0].on_fail_default == value


# --- tables inside a pack ----------------------------------------------------------------------------------------------------


def test_a_table_problem_is_a_pack_issue_with_the_tables_path_and_file_line(tmp_path):
    expect_pack(
        tmp_path,
        {"tables/pick.csv": edit("small,<30,fast", "small,<abc>,fast", PICK)},
        [("L011", "tables/pick.csv", 2, "not a literal")],
    )
    no_default = PICK.rsplit("default,", 1)[0]
    expect_pack(
        tmp_path / "b",
        {"tables/pick.csv": no_default},
        [("L010", "tables/pick.csv", 3, "the last row must be rule_id=default (got 'careful')")],
    )


def test_a_table_that_is_not_nfc_is_l001_at_the_combining_mark(tmp_path):
    text = edit("overfits", "overfits café", PICK)
    expect_pack(tmp_path, {"tables/pick.csv": text}, [("L001", "tables/pick.csv", "́", "NFC")])


def test_a_table_file_name_that_is_not_a_table_path_is_l005(tmp_path):
    expect_pack(tmp_path, {"tables/-x.csv": PICK}, [("L005", "tables/-x.csv", None, "lives at skills/demo.picking/tables/")])


def test_table_keys_are_the_csv_files_directly_under_tables_sorted(tmp_path):
    extra = {
        "tables/aaa.csv": PICK,
        "tables/UPPER.CSV": "not a table\n",
        "tables/sub/x.csv": "not a table\n",
        "tables/notes.txt": "x\n",
    }
    assert the_pack(make_root(tmp_path, extra)).tables == ("aaa.csv", "pick.csv")


# --- templates and rubrics ---------------------------------------------------------------------------------------------------

TEMPLATE_ERRORS = [
    pytest.param('{"$id": "art-contract:Pick"}', None, "art-contract:<schema id>", id="a-schema-id-with-a-capital"),
    pytest.param('{"$id": "art-contract:pick_result"}', None, "art-contract:<schema id>", id="a-schema-id-without-a-version"),
    pytest.param('{"$id": "art-contract:"}', None, "art-contract:<schema id>", id="an-empty-schema-id"),
    pytest.param('{"$id": "https://example.com/pick.v1"}', None, "art-contract:<schema id>", id="another-scheme"),
    pytest.param('{"$id": 5}', None, "art-contract:<schema id>", id="a-number"),
    pytest.param('{"type": "object"}', None, "art-contract:<schema id>", id="no-id"),
    pytest.param("[1, 2]", None, "JSON object", id="not-an-object"),
    pytest.param("{", (1, 2), "not valid JSON", id="not-JSON"),
    pytest.param('{\n  "a": 1,\n  "b": }\n', (3, 8), "not valid JSON", id="not-JSON-with-a-line"),
    pytest.param("", (1, 1), "not valid JSON", id="empty"),
]


@pytest.mark.parametrize("text,at,fragment", TEMPLATE_ERRORS)
def test_a_schema_template_without_an_art_contract_id_is_l005(tmp_path, text, at, fragment):
    expect_pack(
        tmp_path, {"templates/pick_result.schema.json": text}, [("L005", "templates/pick_result.schema.json", at, fragment)]
    )


def test_schema_ids_come_from_the_schema_json_files_directly_under_templates_sorted(tmp_path):
    extra = {
        "templates/a_second.schema.json": '{"$id": "art-contract:a_second.v2"}',
        "templates/same.schema.json": TEMPLATE,
        "templates/notes.md": "# notes\n",
        "templates/x.json": "not json at all",
        "templates/sub/y.schema.json": "{",
        "templates/z.schema.json.bak": "{",
    }
    assert the_pack(make_root(tmp_path, extra)).schema_ids == ("a_second.v2", "pick_result.v1")


def test_rubrics_are_the_md_files_directly_under_rubrics_sorted(tmp_path):
    extra = {
        "rubrics/b.md": "b\n",
        "rubrics/a.md": "a\n",
        "rubrics/sub/c.md": "c\n",
        "rubrics/d.txt": "d\n",
        "rubrics/E.MD": "e\n",
    }
    assert the_pack(make_root(tmp_path, extra)).rubrics == tuple(
        f"{PACK_DIR}/rubrics/{n}" for n in ("a.md", "b.md", "pick.v1.md")
    )


# --- a pack with several problems, and the shipped packs ---------------------------------------------------------------------


def test_every_problem_of_every_file_of_a_pack_is_reported_together(tmp_path):
    changes = {
        "SKILL.md": edit("name: demo.picking", "name: demo.other", SKILL),
        "checks/checks.yaml": edit("demo.check_one:", "Bad:", CHECKS),
        "tables/pick.csv": PICK.rsplit("default,", 1)[0],
        "templates/pick_result.schema.json": '{"$id": "x"}',
        "templates/notes.txt": b"\xff",
    }
    expect_pack(
        tmp_path,
        changes,
        [
            ("L005", "SKILL.md", "name: demo.other", "directory"),
            ("L014", "checks/checks.yaml", "Bad:", "is not a check id"),
            ("L010", "tables/pick.csv", 3, "the last row must be rule_id=default"),
            ("L005", "templates/pick_result.schema.json", None, "art-contract"),
            ("L001", "templates/notes.txt", (1, 1), "not valid UTF-8"),
        ],
    )


SHIPPED_PACKS = sorted(
    p.name for p in (ROOT / "skills").iterdir() if p.is_dir() and p.name != "_shared" and not p.name.startswith(("_", "."))
)


@pytest.mark.parametrize("name", SHIPPED_PACKS)
def test_a_shipped_pack_loads_or_reports_only_the_issues_the_contract_predicts(name):
    try:
        pack = load_pack(ROOT / "skills" / name, root=ROOT)
    except ContentError as error:
        # the content track fixes these; a fixed pack reports fewer of them, never a new one
        for issue in error.issues:
            assert (
                issue.code == "L014"
                and issue.path == f"skills/{name}/checks/checks.yaml"
                and "is not a check id" in issue.message
            ), issue
        assert name == "stats.test_selection"
    else:
        assert pack.spec.name == name and pack.path == f"skills/{name}"
        # rubrics are required only by a critic step (M3a 328): a pack with no critic ships none; a rubrics/ folder must load
        assert pack.rubrics or not (ROOT / "skills" / name / "rubrics").is_dir()
        # a pack with no method choice ships no decision table (math.verify, M4b Revision 16); a tables/ folder must load
        assert pack.tables or not (ROOT / "skills" / name / "tables").is_dir()
        assert pack.digest == pack_digest_of_directory(ROOT / "skills" / name)


def pack_digest_of_directory(directory: Path) -> str:
    """The pack digest of a real directory, worked out from the contract's words by walking it with os.walk."""
    files = {}
    for top in ("tables", "checks", "templates", "rubrics"):
        for folder, names, found in os.walk(directory / top):
            names[:] = [n for n in names if not n.startswith(".") and n != "__pycache__"]
            for name in found:
                if name.startswith(".") or name.endswith((".pyc", ".pyo")):
                    continue
                path = Path(folder) / name
                files[path.relative_to(directory).as_posix()] = path
    files["SKILL.md"] = directory / "SKILL.md"
    suffixes = {".csv", ".json", ".md", ".mustache", ".py", ".r", ".rmd", ".sql", ".toml", ".txt", ".yaml", ".yml"}
    sums = {}
    for name, path in files.items():
        data = path.read_bytes()
        sums[name] = hashlib.sha256(data.replace(b"\r\n", b"\n") if path.suffix.lower() in suffixes else data).hexdigest()
    return digest({"files": [[name, sums[name]] for name in sorted(sums)]})


def test_the_shipped_packs_that_load_have_the_checks_tables_and_schemas_of_their_files():
    ml = load_pack(ROOT / "skills" / "ml.validation_design", root=ROOT)
    assert [c.id for c in ml.checks] == ["leak.feature_after_label", "leak.split_disjoint", "leak.temporal_split",
                                          "model.holdout_fingerprint_match"]
    assert (ml.tables, ml.schema_ids) == (("cv_scheme.csv",), ("split_spec.v1",))
    db = load_pack(ROOT / "skills" / "db.selection", root=ROOT)
    assert (db.checks, db.tables, db.schema_ids) == ((), ("db_selection.csv",), ())
    assert db.rubrics == ("skills/db.selection/rubrics/db_selection.v1.md",)
    assert db.spec.provides.templates == ("templates/db_selection_adr.md",) and db.spec.desk == "data_engineer.db_design"


# --- 2.9 the catalogue -------------------------------------------------------------------------------------------------------


def make_content(tmp_path: Path, changes: dict[str, str | bytes | None] | None = None) -> Path:
    """A copy of the basic content root. `changes` maps root-relative paths to new content, or to None to remove the file."""
    root = tmp_path / "root"
    shutil.copytree(BASIC, root)
    for rel, content in (changes or {}).items():
        if content is None:
            (root / rel).unlink()
        else:
            put(root / rel, content)
    return root


def second_pack(name: str = "demo.other", *, table: str = "pick.csv", checks: str | None = None) -> dict[str, str | bytes]:
    """The files of one more valid pack: the basic pack under another name, its check ids renamed unless `checks` is given."""
    skipped = ("SKILL.md", "tables/pick.csv", "checks/checks.yaml")
    files: dict[str, str | bytes] = {
        f"skills/{name}/{rel}": (BASIC / PACK_DIR / rel).read_bytes() for rel in COVERED if rel not in skipped
    }
    files[f"skills/{name}/SKILL.md"] = SKILL.replace("name: demo.picking", f"name: {name}").replace(
        "tables/pick.csv", f"tables/{table}"
    )
    files[f"skills/{name}/tables/{table}"] = PICK
    files[f"skills/{name}/checks/checks.yaml"] = (
        CHECKS.replace("demo.check", f"{name.split('.')[1]}.check") if checks is None else checks
    )
    return files


def another_cookbook(area: str, name: str) -> dict[str, str]:
    text = edit("area: demo", f"area: {area}", edit("id: demo.pick_method", f"id: {area}.{name}"))
    return {f"cookbooks/{area}/{name}.md": text}


def test_the_basic_content_root_loads_whole(tmp_path):
    root = make_content(tmp_path)
    catalogue = load_catalogue(root)
    assert list(catalogue.cookbooks) == ["demo.pick_method"]
    assert catalogue.cookbooks["demo.pick_method"] == load_cookbook(root / GOOD_PATH, root=root)
    assert list(catalogue.packs) == [PACK] and catalogue.packs[PACK] == load_pack(root / PACK_DIR, root=root)
    assert catalogue.tables == {"pick.csv": load_table(root / PACK_DIR / "tables" / "pick.csv", root=root, pack=PACK)}
    pack_entries = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert sorted(pack_entries) == ["demo.check_one", "demo.check_three", "demo.check_two"]
    assert catalogue.checks["demo.check_one"] == CheckInfo(
        id="demo.check_one", pack=PACK, on_fail_default="gate", blocking_default=True,
        entry={"entry": "demo:check_one", "binds": {"x": "$artifact.analysis.x"}, "on_fail_default": "gate",
               "citation": "test fixture (M5a 6.2)"},
    )
    defaults = {  # M5a 6.4's on_fail_default and blocking_default of each platform check
        "report.numbers_traced": ("retry", True), "report.citations_resolve": ("retry", True),
        "report.claims_cited": ("retry", True), "report.sections_present": ("retry", True),
        "report.limitations_present": ("retry", True), "report.prereg_adherence": ("gate", True),
        "report.why_not_present": ("retry", True), "schema.json": ("retry", True),
        "schema.method_choice_within_options": ("retry", True), "schema.scheme_matches_choice": ("gate", True),
        "stat.method_matches_choice": ("retry", True), "stat.prereg_followed": ("gate", True), "repro.seeded": ("warn", False),
    }
    assert set(defaults) == PLATFORM_CHECK_IDS and {k: v for k, v in catalogue.checks.items() if v.pack == "platform"} == {
        i: CheckInfo(id=i, pack="platform", on_fail_default=on_fail, blocking_default=blocking)
        for i, (on_fail, blocking) in defaults.items()
    }
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1", "pick_result.v1"})
    assert catalogue.issues == ()
    assert load_catalogue(root) == catalogue  # reading is repeatable


def test_a_catalogue_is_a_frozen_dataclass_with_the_contracts_fields(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path))
    assert [f.name for f in dataclasses.fields(Catalogue)] == ["cookbooks", "packs", "tables", "checks", "schema_ids", "issues"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        catalogue.issues = ()  # type: ignore[misc]
    assert isinstance(catalogue.schema_ids, frozenset) and isinstance(catalogue.issues, tuple)


def test_areas_files_and_packs_are_visited_in_code_point_order(tmp_path):
    changes = {
        **another_cookbook("zzz", "last"),
        **another_cookbook("aaa", "first"),
        **another_cookbook("demo", "alpha"),
        **second_pack("demo.beta", table="beta.csv"),
        **second_pack("demo.alpha", table="alpha.csv"),
    }
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.issues == ()
    assert list(catalogue.cookbooks) == ["aaa.first", "demo.alpha", "demo.pick_method", "zzz.last"]
    assert list(catalogue.packs) == ["demo.alpha", "demo.beta", PACK]


def test_a_cookbook_with_issues_is_left_out_and_its_issues_are_kept(tmp_path):
    catalogue = load_catalogue(
        make_content(tmp_path, {"cookbooks/demo/broken.md": "no front matter here\n", **another_cookbook("demo", "second")})
    )
    assert list(catalogue.cookbooks) == ["demo.pick_method", "demo.second"] and list(catalogue.packs) == [PACK]
    assert [(i.code, i.path, i.line, i.column) for i in catalogue.issues] == [("L005", "cookbooks/demo/broken.md", 1, 1)]


@pytest.mark.parametrize(
    "name,text,code",
    [
        ("checks/checks.yaml", edit("demo.check_one:", "Bad:", CHECKS), "L014"),
        ("tables/pick.csv", PICK.rsplit("default,", 1)[0], "L010"),
        ("templates/pick_result.schema.json", '{"$id": "x"}', "L005"),
        ("SKILL.md", edit("name: demo.picking", "name: demo.other", SKILL), "L005"),
    ],
)
def test_a_pack_with_any_issue_is_left_out_whole(tmp_path, name, text, code):
    catalogue = load_catalogue(make_content(tmp_path, {f"{PACK_DIR}/{name}": text}))
    pack_entries = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert (catalogue.packs, catalogue.tables, pack_entries) == ({}, {}, {})
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1"})  # the pack's own schema id is gone too
    assert [i.code for i in catalogue.issues] == [code] and catalogue.issues[0].path == f"{PACK_DIR}/{name}"
    assert list(catalogue.cookbooks) == ["demo.pick_method"]  # a cookbook is not checked against packs


def test_two_packs_with_a_table_of_the_same_basename_are_both_out_l013(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, second_pack("demo.other")))
    pack_entries = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert (catalogue.packs, catalogue.tables, pack_entries) == ({}, {}, {})
    assert [(i.code, i.path, i.message) for i in catalogue.issues] == [
        ("L013", "skills/demo.other/tables/pick.csv", "table pick.csv is also in pack demo.picking"),
        ("L013", f"{PACK_DIR}/tables/pick.csv", "table pick.csv is also in pack demo.other"),
    ]


def test_a_pack_that_does_not_load_still_counts_for_l013(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, {"skills/demo.broken/tables/pick.csv": PICK}))
    assert [(i.code, i.path) for i in catalogue.issues] == [
        ("L005", "skills/demo.broken"),
        ("L013", "skills/demo.broken/tables/pick.csv"),
        ("L013", f"{PACK_DIR}/tables/pick.csv"),
    ]
    assert (catalogue.packs, catalogue.tables) == ({}, {})


def test_two_packs_that_differ_in_their_table_names_are_both_kept(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, second_pack("demo.other", table="other.csv")))
    assert catalogue.issues == () and list(catalogue.packs) == ["demo.other", PACK]
    assert sorted(catalogue.tables) == ["other.csv", "pick.csv"] and catalogue.tables["other.csv"].pack == "demo.other"
    assert catalogue.tables["other.csv"].path == "skills/demo.other/tables/other.csv"
    pack_entries = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert sorted(pack_entries) == [
        "demo.check_one",
        "demo.check_three",
        "demo.check_two",
        "other.check_one",
        "other.check_three",
        "other.check_two",
    ]
    assert {check.pack for check in pack_entries.values()} == {PACK, "demo.other"}


def test_a_check_id_defined_in_two_packs_puts_both_packs_out_l014(tmp_path):
    changes = second_pack("demo.other", table="other.csv", checks=CHECKS.replace("demo.check_two", "demo.second_two"))
    catalogue = load_catalogue(make_content(tmp_path, changes))
    pack_entries = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert (catalogue.packs, catalogue.tables, pack_entries) == ({}, {}, {})
    assert [(i.code, i.path, i.message) for i in catalogue.issues] == [
        ("L014", "skills/demo.other/checks/checks.yaml", "check demo.check_one is also defined in pack demo.picking"),
        ("L014", "skills/demo.other/checks/checks.yaml", "check demo.check_three is also defined in pack demo.picking"),
        ("L014", f"{PACK_DIR}/checks/checks.yaml", "check demo.check_one is also defined in pack demo.other"),
        ("L014", f"{PACK_DIR}/checks/checks.yaml", "check demo.check_three is also defined in pack demo.other"),
    ]


def test_a_pack_that_declares_a_platform_check_id_is_left_out_l014_and_the_platform_entry_stays(tmp_path):
    text = CHECKS + 'report.numbers_traced:\n  entry: demo:check_one\n  citation: "a fixture citation"\n'
    catalogue = load_catalogue(make_content(tmp_path, {f"{PACK_DIR}/checks/checks.yaml": text}))
    assert (catalogue.packs, catalogue.tables) == ({}, {}) and "pick_result.v1" not in catalogue.schema_ids
    message = "check report.numbers_traced is a platform check (M5a 6.4); a pack cannot define it"
    assert [(i.code, i.path, i.message) for i in catalogue.issues] == [("L014", f"{PACK_DIR}/checks/checks.yaml", message)]
    assert catalogue.checks["report.numbers_traced"] == CheckInfo(
        id="report.numbers_traced", pack="platform", on_fail_default="retry", blocking_default=True
    )
    assert {check.pack for check in catalogue.checks.values()} == {"platform"} and set(catalogue.checks) == PLATFORM_CHECK_IDS


def test_a_pack_that_shares_nothing_survives_a_neighbours_trouble(tmp_path):
    changes = {**second_pack("demo.other", table="other.csv"), "skills/demo.other/checks/checks.yaml": "Bad:\n  entry: x\n"}
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert list(catalogue.packs) == [PACK] and list(catalogue.tables) == ["pick.csv"]
    assert [(i.code, i.path, i.line, i.column) for i in catalogue.issues] == [
        ("L014", "skills/demo.other/checks/checks.yaml", 1, 1)
    ]


def test_only_the_expected_directories_and_files_are_read(tmp_path):
    changes = {
        "skills/_shared/decision_table.py": "x = 1\n",
        "skills/_shared/tables/pick.csv": PICK,
        "skills/README.md": "# skills\n",
        "skills/__pycache__/x.pyc": b"\x00",
        "skills/.hidden/SKILL.md": "garbage",
        "cookbooks/README.md": "# cookbooks\n",
        "cookbooks/goldens/some.md": "garbage",
        "cookbooks/demo/notes.txt": "garbage",
        "cookbooks/demo/goldens/g.md": "garbage",
        "cookbooks/demo/sub/deeper.md": "garbage",
        "contracts/readme.json": "{}",
        "contracts/Tabular.v1.json": "{}",
        "contracts/x.v1.txt": "x",
        "contracts/sub/z.v1.json": "{}",
        "contracts/nope.v1x.json": "{}",
    }
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.issues == () and list(catalogue.cookbooks) == ["demo.pick_method"] and list(catalogue.packs) == [PACK]
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1", "pick_result.v1"})


def test_a_stray_directory_in_skills_is_l005_not_silently_skipped(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, {"skills/notes/readme.txt": "x"}))
    assert [(i.code, i.path) for i in catalogue.issues] == [("L005", "skills/notes")] and list(catalogue.packs) == [PACK]


@pytest.mark.parametrize("name", ["cookbooks", "skills", "contracts"])
def test_a_missing_top_level_directory_is_l005(tmp_path, name):
    root = make_content(tmp_path)
    shutil.rmtree(root / name)
    with pytest.raises(ContentError) as error:
        load_catalogue(root)
    assert only(error).code == "L005" and only(error).path == name and "not a directory" in only(error).message
    put(root / name, "a file, not a directory\n")
    with pytest.raises(ContentError) as error:
        load_catalogue(root)
    assert only(error).path == name


def test_schema_ids_are_the_contract_stems_and_the_packs_ids(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, {"contracts/extra.v3.json": "{}", "contracts/split_spec.v1.json": "{}"}))
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1", "pick_result.v1", "extra.v3", "split_spec.v1"})
    left_out = load_catalogue(make_content(tmp_path / "b", {f"{PACK_DIR}/checks/checks.yaml": "Bad:\n  entry: x\n"}))
    assert "pick_result.v1" not in left_out.schema_ids and "tabular.v1" in left_out.schema_ids


def test_the_catalogue_is_never_silently_partial(tmp_path):
    changes = {
        **another_cookbook("demo", "second"),
        "cookbooks/demo/broken.md": "x\n",
        **second_pack("demo.other", table="other.csv"),
        "skills/demo.other/rubrics/pick.v1.md": b"\xff",
    }
    root = make_content(tmp_path, changes)
    catalogue = load_catalogue(root)
    for path in sorted((root / "cookbooks").glob("*/*.md")):
        rel = path.relative_to(root).as_posix()
        assert rel in {c.path for c in catalogue.cookbooks.values()} or any(i.path == rel for i in catalogue.issues), rel
    for path in sorted((root / "skills").iterdir()):
        assert path.name in catalogue.packs or any(i.path.startswith(f"skills/{path.name}") for i in catalogue.issues), path.name
    assert list(catalogue.packs) == [PACK] and len(catalogue.issues) == 2


def test_issue_order_does_not_depend_on_the_order_the_files_were_made(tmp_path):
    files = {"cookbooks/demo/b.md": "x\n", "cookbooks/demo/a.md": "y\n", "cookbooks/aaa/z.md": "z\n"}
    first = load_catalogue(make_content(tmp_path / "one", files))
    second = load_catalogue(make_content(tmp_path / "two", dict(reversed(list(files.items())))))
    assert first.issues == second.issues
    assert [i.path for i in first.issues] == ["cookbooks/aaa/z.md", "cookbooks/demo/a.md", "cookbooks/demo/b.md"]


SHIPPED_ISSUES = [
    ("cookbooks/ts/forecast_univariate.md", "L007"),
    ("cookbooks/ts/forecast_univariate.md", "L008"),
    ("skills/stats.test_selection/checks/checks.yaml", "L014"),
]


def test_the_shipped_content_loads_or_reports_only_the_issues_the_contract_predicts():
    catalogue = load_catalogue(ROOT)
    for issue in catalogue.issues:
        assert (issue.path, issue.code) in SHIPPED_ISSUES, issue  # the content track fixes these; a fixed tree reports fewer
    kept = {c.path for c in catalogue.cookbooks.values()}
    for rel in SHIPPED_COOKBOOKS:
        assert rel in kept or any(i.path == rel for i in catalogue.issues), rel
    assert {"db.select_engine", "ml.tabular_classification", "stats.ab_test"} <= set(catalogue.cookbooks)
    assert {"db.selection", "ml.validation_design"} <= set(catalogue.packs)
    assert {"cv_scheme.csv", "db_selection.csv"} <= set(catalogue.tables) and "split_spec.v1" in catalogue.schema_ids
    assert {"leak.temporal_split", "leak.split_disjoint", "leak.feature_after_label"} <= set(catalogue.checks)
    assert all(table.pack in catalogue.packs for table in catalogue.tables.values())


# --- the digest golden: contracts/golden/content_digests.v1.json (2.8) ---------------------------------------------------------

DIGEST_GOLDEN = json.loads((GOLDEN / "content_digests.v1.json").read_bytes())
G_COOKBOOK, G_PACK, G_TABLE = DIGEST_GOLDEN["cookbook"], DIGEST_GOLDEN["pack"], DIGEST_GOLDEN["table"]
ENDINGS = pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def variant_name(variant: dict) -> str:
    return variant["name"]


def apply_variant(text: str, variant: dict) -> str:
    """`text` after the variant's edit: `replace` is [old, new] swapped once, `append` is added at the end."""
    if "replace" in variant:
        old, new = variant["replace"]
        assert text.count(old) == 1, variant["name"]
        text = text.replace(old, new, 1)
    return text + variant.get("append", "")


def write_pack(root: Path, files: dict[str, str | bytes], ending: str = "\n") -> Path:
    """Write the pack-relative `files` under root/skills/demo.picking: a text file gets `ending`, bytes are written as given."""
    for name, content in files.items():
        put(root / PACK_DIR / name, content if isinstance(content, bytes) else content.replace("\n", ending))
    return root / PACK_DIR


def test_the_digest_golden_has_its_parts_and_its_source():
    assert set(DIGEST_GOLDEN) == {"source", "cookbook", "pack", "table"} and "docs/contracts/M3a.md" in DIGEST_GOLDEN["source"]
    assert G_COOKBOOK["path"] == "cookbooks/demo/pick_method.md" and G_PACK["path"] == PACK_DIR
    assert G_TABLE["path"] == f"{PACK_DIR}/tables/pick.csv"


def test_the_golden_texts_are_the_fixture_files():
    assert G_COOKBOOK["text"] == lf(BASIC / G_COOKBOOK["path"])
    assert G_PACK["files"] == {name: lf(BASIC / G_PACK["path"] / name) for name in COVERED}
    assert G_TABLE["text"] == lf(BASIC / G_TABLE["path"]) == PICK


def test_the_golden_digests_follow_from_the_inline_text_by_the_contracts_rules_without_the_loaders():
    cookbook = G_COOKBOOK["digest_input"]
    assert set(cookbook) == {"front_matter", "body"} and cookbook["body"] == G_COOKBOOK["text"].split("---\n", 2)[2]
    assert jcs(cookbook).decode("utf-8") == G_COOKBOOK["jcs"]
    assert digest(cookbook) == G_COOKBOOK["digest"] == hashlib.sha256(G_COOKBOOK["jcs"].encode("utf-8")).hexdigest()

    sums = {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in G_PACK["files"].items()}
    assert sums == G_PACK["file_sha256"]
    pack = {"files": [[name, sums[name]] for name in sorted(sums)]}
    assert G_PACK["digest_input"] == pack and jcs(pack).decode("utf-8") == G_PACK["jcs"]
    assert digest(pack) == G_PACK["digest"] == hashlib.sha256(G_PACK["jcs"].encode("utf-8")).hexdigest()

    assert G_TABLE["digest"] == hashlib.sha256(G_TABLE["text"].encode("utf-8")).hexdigest() == sums["tables/pick.csv"]


def test_the_golden_front_matter_keeps_a_date_and_the_key_on_as_strings():
    front = G_COOKBOOK["digest_input"]["front_matter"]
    assert front["changelog"][0]["date"] == "2026-11-01"
    assert [step["retry"]["on"] for step in front["steps"] if "on" in step.get("retry", {})] == [
        ["acceptance_failed"],
        ["transient", "acceptance_failed"],
        ["acceptance_failed"],
    ]


@ENDINGS
def test_the_loaders_give_the_golden_digests_from_lf_and_crlf_copies(tmp_path, ending):
    loaded = load_cookbook(
        put(tmp_path / "c" / G_COOKBOOK["path"], G_COOKBOOK["text"].replace("\n", ending)), root=tmp_path / "c"
    )
    assert loaded.digest == G_COOKBOOK["digest"]
    assert json.loads(json.dumps(loaded.front_matter)) == G_COOKBOOK["digest_input"]["front_matter"]
    pack = load_pack(write_pack(tmp_path / "p", G_PACK["files"], ending), root=tmp_path / "p")
    assert pack.digest == G_PACK["digest"]
    table = load_table(
        put(tmp_path / "t" / G_TABLE["path"], G_TABLE["text"].replace("\n", ending)), root=tmp_path / "t", pack=PACK
    )
    assert table.digest == G_TABLE["digest"]


@ENDINGS
@pytest.mark.parametrize("variant", G_COOKBOOK["same_digest"], ids=variant_name)
def test_a_cookbook_edit_the_golden_calls_harmless_keeps_the_digest(tmp_path, variant, ending):
    text = apply_variant(G_COOKBOOK["text"], variant)
    assert (text == G_COOKBOOK["text"]) == variant.get("crlf", False)
    assert (
        load_cookbook(put(tmp_path / G_COOKBOOK["path"], text.replace("\n", ending)), root=tmp_path).digest
        == G_COOKBOOK["digest"]
    )


@ENDINGS
@pytest.mark.parametrize("variant", G_COOKBOOK["changed_digest"], ids=variant_name)
def test_a_cookbook_edit_the_golden_calls_a_change_gives_its_digest(tmp_path, variant, ending):
    text = apply_variant(G_COOKBOOK["text"], variant)
    assert text != G_COOKBOOK["text"]
    assert (
        load_cookbook(put(tmp_path / G_COOKBOOK["path"], text.replace("\n", ending)), root=tmp_path).digest == variant["digest"]
    )


@ENDINGS
def test_files_the_pack_digest_skips_or_does_not_cover_leave_the_golden_digest(tmp_path, ending):
    files = {**G_PACK["files"], **{name: b"x = 1\r\n" for name in G_PACK["ignored_files"]}}
    assert len(files) == len(G_PACK["files"]) + len(G_PACK["ignored_files"]) and not set(G_PACK["files"]) & set(
        G_PACK["ignored_files"]
    )
    assert load_pack(write_pack(tmp_path, files, ending), root=tmp_path).digest == G_PACK["digest"]


@ENDINGS
@pytest.mark.parametrize("variant", G_PACK["changed_digest"], ids=variant_name)
def test_a_pack_edit_or_added_file_gives_the_golden_digest(tmp_path, variant, ending):
    files: dict[str, str | bytes] = dict(G_PACK["files"])
    if "edit" in variant:
        spec = variant["edit"]
        assert files[spec["file"]].count(spec["old"]) == 1
        files[spec["file"]] = files[spec["file"]].replace(spec["old"], spec["new"], 1)
    files |= variant.get("add", {})
    files |= {name: bytes.fromhex(data) for name, data in variant.get("add_hex", {}).items()}
    assert files != G_PACK["files"]
    assert load_pack(write_pack(tmp_path, files, ending), root=tmp_path).digest == variant["digest"]


def test_the_golden_variants_are_distinct_and_the_changed_ones_really_differ():
    for part, kind in ((G_COOKBOOK, "cookbook"), (G_PACK, "pack")):
        names = [v["name"] for v in part.get("same_digest", []) + part["changed_digest"]]
        assert len(set(names)) == len(names), kind
        digests = [v["digest"] for v in part["changed_digest"]]
        assert (
            all(SHA256_HEX.fullmatch(d) for d in digests) and part["digest"] not in digests and len(set(digests)) == len(digests)
        ), kind
    assert all("digest" not in v for v in G_COOKBOOK["same_digest"])
    assert all(SHA256_HEX.fullmatch(d) for d in (G_COOKBOOK["digest"], G_PACK["digest"], G_TABLE["digest"]))
    assert "crlf line ends" in [v["name"] for v in G_COOKBOOK["same_digest"]]


# --- M3-1 fix round: M3a-D49 (nesting), the review's findings and the mutation pass --------------------------------------------


def at_index(text: str, index: int) -> tuple[int, int]:
    return text.count("\n", 0, index) + 1, index - (text.rfind("\n", 0, index) + 1) + 1


def nested(levels: int) -> str:
    return "[" * levels + "x" + "]" * levels


ACCEPT_ARGS = "args: {min: 10}"
CHECKS_PATH = f"{PACK_DIR}/checks/checks.yaml"
TEMPLATE_PATH = f"{PACK_DIR}/templates/pick_result.schema.json"


def cookbook_nested(depth: int, text: str = GOOD) -> str:
    """The good cookbook with a list nested so that the deepest collection is `depth` deep (its args sit at depth 6)."""
    return edit(ACCEPT_ARGS, f"args: {{min: {nested(depth - 6)}}}", text)


def checks_nested(depth: int) -> str:
    """The good checks.yaml with a list nested so that the deepest collection is `depth` deep (an entry sits at depth 2, its
    `args` at depth 3)."""
    return edit("  entry: demo:check_one\n", f"  entry: demo:check_one\n  args: {{extra: {nested(depth - 3)}}}\n", CHECKS)


def template_nested(depth: int) -> str:
    return '{"$id": "art-contract:pick_result.v1", "x": ' + "[" * (depth - 1) + "1" + "]" * (depth - 1) + "}"


def deeper(frames: int, call):
    return call() if frames == 0 else deeper(frames - 1, call)


def test_front_matter_32_deep_loads_and_33_is_l003_at_the_bracket(tmp_path):
    assert list(load_catalogue(make_content(tmp_path / "a", {GOOD_PATH: cookbook_nested(32)})).cookbooks) == ["demo.pick_method"]
    for depth in (33, 98):                                  # 96 to 98 used to crash LoadedCookbook; the cap comes first
        text = cookbook_nested(depth)
        catalogue = load_catalogue(make_content(tmp_path / f"d{depth}", {GOOD_PATH: text}))
        line, column = at_index(text, text.index(nested(depth - 6)) + 26)   # bracket k of the nested list opens depth 6 + k
        assert catalogue.cookbooks == {} and [(i.code, i.path, i.line, i.column) for i in catalogue.issues] == [
            ("L003", GOOD_PATH, line, column)
        ]
        assert "nested more than 32 deep" in catalogue.issues[0].message


def test_checks_yaml_32_deep_loads_and_33_is_l003_at_the_bracket(tmp_path):
    assert list(load_catalogue(make_content(tmp_path / "a", {CHECKS_PATH: checks_nested(32)})).packs) == [PACK]
    text = checks_nested(33)
    catalogue = load_catalogue(make_content(tmp_path / "b", {CHECKS_PATH: text}))
    line, column = at_index(text, text.index(nested(30)) + 29)
    assert catalogue.packs == {} and [(i.code, i.path, i.line, i.column) for i in catalogue.issues] == [
        ("L003", CHECKS_PATH, line, column)
    ]


def test_a_schema_template_32_deep_loads_and_deeper_is_l005_at_the_bracket_without_a_recursion_error(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path / "a", {TEMPLATE_PATH: template_nested(32)}))
    assert list(catalogue.packs) == [PACK] and "pick_result.v1" in catalogue.schema_ids
    for depth in (33, 2000):
        text = template_nested(depth)
        catalogue = load_catalogue(make_content(tmp_path / f"d{depth}", {TEMPLATE_PATH: text}))
        line, column = at_index(text, text.index("[" * (depth - 1)) + 31)   # the 32nd bracket of the list opens depth 33
        assert catalogue.packs == {} and [(i.code, i.path, i.line, i.column) for i in catalogue.issues] == [
            ("L005", TEMPLATE_PATH, line, column)
        ]
        assert "nested more than 32 deep" in catalogue.issues[0].message


def test_brackets_inside_json_strings_do_not_count_for_the_template_depth(tmp_path):
    text = '{"$id": "art-contract:pick_result.v1", "s": "\\"' + "[" * 100 + '", "t": "' + "{" * 100 + '"}'
    assert list(load_catalogue(make_content(tmp_path, {TEMPLATE_PATH: text})).packs) == [PACK]


def test_a_catalogue_does_not_depend_on_the_depth_of_the_callers_stack(tmp_path):
    other = another_cookbook("demo", "deep")
    changes = {
        GOOD_PATH: cookbook_nested(32),
        "cookbooks/demo/deep.md": cookbook_nested(33, other["cookbooks/demo/deep.md"]),
        CHECKS_PATH: checks_nested(32),
        TEMPLATE_PATH: template_nested(32),
    }
    root = make_content(tmp_path, changes)
    direct = load_catalogue(root)
    assert list(direct.cookbooks) == ["demo.pick_method"] and list(direct.packs) == [PACK]
    assert [(i.code, i.path) for i in direct.issues] == [("L003", "cookbooks/demo/deep.md")]
    assert deeper(150, lambda: load_catalogue(root)) == direct


def test_a_recursion_error_is_not_a_content_issue(monkeypatch):
    def too_deep(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(content_module._Loader, "get_single_node", too_deep)
    with pytest.raises(RecursionError):
        load_yaml("a: 1\n", path=PATH, first_line=1)


def test_a_template_the_json_parser_cannot_read_is_l005_not_a_crash(tmp_path):
    text = '{"$id": "art-contract:pick_result.v1", "n": ' + "9" * 5000 + "}"
    expect_pack(
        tmp_path,
        {"templates/pick_result.schema.json": text},
        [("L005", "templates/pick_result.schema.json", None, "not valid JSON")],
    )


@pytest.mark.parametrize("sign", ["", "-", "+"])
def test_an_int_with_thousands_of_leading_zeros_is_its_value(sign):
    data, _ = load_yaml(f"a: {sign}{'0' * 5000}10\nb: [{'0' * 4400}7]\nc: {'0' * 5000}\n", path=PATH, first_line=2)
    assert data == {"a": -10 if sign == "-" else 10, "b": [7], "c": 0}


def test_a_huge_int_is_l003_not_a_crash():
    with pytest.raises(ContentError) as error:
        load_yaml("a: 1" + "0" * 5000 + "\n", path=PATH, first_line=2)
    assert (only(error).code, only(error).line) == ("L003", 2)


def test_zero_padded_ints_load_in_a_cookbook_and_in_checks_yaml(tmp_path):
    padded = "0" * 4400
    cookbook = edit("size: {type: int, min: 1, default: 10,", f"size: {{type: int, min: 1, default: {padded}10,")
    checks = edit("  entry: demo:check_one\n", f"  entry: demo:check_one\n  args: {{weight: {padded}1}}\n", CHECKS)
    catalogue = load_catalogue(make_content(tmp_path, {GOOD_PATH: cookbook, CHECKS_PATH: checks}))
    assert catalogue.issues == () and catalogue.cookbooks["demo.pick_method"].spec.params["size"].default == 10


@pytest.mark.parametrize("with_file", [True, False])
def test_a_skill_md_that_is_not_a_regular_file_is_l005(tmp_path, with_file):
    root = make_root(tmp_path)
    (root / PACK_DIR / "SKILL.md").unlink()
    (root / PACK_DIR / "SKILL.md").mkdir()
    if with_file:
        put(root / PACK_DIR / "SKILL.md" / "inner.txt", "x")
    for issues in (pack_issues(root), list(load_catalogue(root).issues)):
        skill = [i for i in issues if i.path == f"{PACK_DIR}/SKILL.md"]
        assert [i.code for i in skill] == ["L005"] and "regular file" in skill[0].message
    assert load_catalogue(root).packs == {}


@pytest.mark.parametrize("separator", ["\u2028", "\u0085", "\u2029"])
def test_issue_lines_count_newlines_only(separator):
    text = f"a: 'x{separator}y'\nb: 1\nb: 2\n"
    with pytest.raises(ContentError) as error:
        load_yaml(text, path=PATH, first_line=2)
    issue = only(error)
    assert (issue.code, issue.line, issue.column) == ("L003", 4, 1) and "first at line 3" in issue.message


def test_the_arithmetic_failure_of_a_huge_int_result_is_an_arithmetic_failure():
    with pytest.raises(ArithmeticFailure):
        resolve_arithmetic("$params.a + " + "9" * 4400, {"a": 1})


def test_arithmetic_rounds_at_28_digits_exactly():
    one = {"x": 1}
    assert resolve_arithmetic("$params.x * 1000000000000000000000000001 - 1000000000000000000000000000 * $params.x", one) == 1
    assert resolve_arithmetic("$params.x * 10000000000000000000000000001 - 10000000000000000000000000000 * $params.x", one) == 0


def test_the_nfc_column_is_found_by_halving_not_by_trying_every_prefix(monkeypatch):
    line = "a" * 4000 + "e\u0301" + "b" * 100
    calls = []
    real = unicodedata.is_normalized
    monkeypatch.setattr(unicodedata, "is_normalized", lambda form, text: calls.append(len(text)) or real(form, text))
    with pytest.raises(ContentError) as error:
        normalise_text(f"ok\n{line}\n".encode(), path=PATH, require_nfc=True)
    assert (only(error).line, only(error).column) == (2, 4002)
    assert len(calls) < 40, len(calls)


@pytest.mark.parametrize("line", ["e\u0301", "ab\u1100\u1161", "o\u0308", "a" * 9 + "\u212b"])
def test_the_nfc_column_is_the_first_prefix_that_is_not_nfc(line):
    expected = next(j for j in range(1, len(line) + 1) if not unicodedata.is_normalized("NFC", line[:j]))
    with pytest.raises(ContentError) as error:
        normalise_text(f"{line}\n".encode(), path=PATH, require_nfc=True)
    assert (only(error).line, only(error).column) == (1, expected)


def test_a_path_with_a_dot_segment_is_l005_before_any_file_is_read(tmp_path):
    root = make_content(tmp_path)
    for load_one, path in (
        (load_cookbook, root / "cookbooks" / ".." / ".." / "outside.md"),                 # does not exist: never read
        (load_cookbook, root / "cookbooks" / "demo" / ".." / "demo" / "pick_method.md"),  # exists, but spelled with ..
        (load_pack, root / "skills" / PACK / ".." / PACK),
    ):
        with pytest.raises(ContentError) as error:
            load_one(path, root=root)
        assert only(error).code == "L005" and "`.` or `..`" in only(error).message
    with pytest.raises(ContentError) as error:
        load_table(root / PACK_DIR / "tables" / ".." / "tables" / "pick.csv", root=root, pack=PACK)
    assert only(error).code == "L005" and "`.` or `..`" in only(error).message


def test_a_dot_file_under_tables_is_not_a_table_for_l013(tmp_path):
    changes = {
        **second_pack("demo.other", table="other.csv"),
        f"{PACK_DIR}/tables/.#notes.csv": "x",
        "skills/demo.other/tables/.#notes.csv": "x",
    }
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.issues == () and list(catalogue.packs) == ["demo.other", PACK]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_real_junctions_are_l005(tmp_path):
    import _winapi

    root = make_content(tmp_path / "root")
    target = tmp_path / "target"
    put(target / "x.md", another_cookbook("linked", "x")["cookbooks/linked/x.md"])
    _winapi.CreateJunction(str(target), str(root / "cookbooks" / "linked"))
    tables = tmp_path / "tables_real"
    shutil.move(root / PACK_DIR / "tables", tables)
    _winapi.CreateJunction(str(tables), str(root / PACK_DIR / "tables"))
    with pytest.raises(ContentError) as error:
        load_cookbook(root / "cookbooks" / "linked" / "x.md", root=root)
    assert only(error).code == "L005" and "symbolic links are not allowed" in only(error).message
    with pytest.raises(ContentError) as error:
        load_pack(root / PACK_DIR, root=root)
    assert ("L005", f"{PACK_DIR}/tables") in [(i.code, i.path) for i in error.value.issues]
    catalogue = load_catalogue(root)
    found = {(i.code, i.path) for i in catalogue.issues}
    assert ("L005", "cookbooks/linked/x.md") in found and ("L005", f"{PACK_DIR}/tables") in found
    assert "demo.pick_method" in catalogue.cookbooks and "linked.x" not in catalogue.cookbooks and catalogue.packs == {}


def test_content_error_orders_by_path_then_line_then_column_then_code_then_message():
    def issue(path, line, column, code, message="m"):
        return ContentIssue(code=code, path=path, line=line, column=column, message=message)

    shuffled = [
        issue("b.md", 1, 1, "L001"),
        issue("a.md", 2, 3, "L005", "a"),
        issue("a.md", 2, 3, "L001", "z"),
        issue("a.md", 2, 1, "L009"),
        issue("a.md", 1, 9, "L009"),
        issue("a.md", 5, 1, "L001"),
    ]
    assert [(i.path, i.line, i.column, i.code, i.message) for i in ContentError(shuffled).issues] == [
        ("a.md", 1, 9, "L009", "m"),
        ("a.md", 2, 1, "L009", "m"),
        ("a.md", 2, 3, "L001", "z"),
        ("a.md", 2, 3, "L005", "a"),
        ("a.md", 5, 1, "L001", "m"),
        ("b.md", 1, 1, "L001", "m"),
    ]


def test_a_cookbooks_issues_come_sorted_by_line_not_by_the_order_the_checks_found_them(tmp_path):
    text = edit(TITLE_LINE, 'title: "cost $nope"\n')           # L007 on a line above the L005 below, which is found first
    close = text.index("\n---\n")
    text = text[:close] + "\ndigest: abc" + text[close:]
    issues = issues_of(tmp_path, text)
    assert [(i.code, i.line) for i in issues] == [("L007", where(text, "title:")[0]), ("L005", where(text, "digest:")[0])]


def test_a_packs_issues_come_sorted_by_path_not_by_the_order_the_files_were_read(tmp_path):
    # the template is read first, the checks after it
    changes = {"templates/bad name.json": b"x", "checks/checks.yaml": edit("demo.check_one:", "Bad:", CHECKS)}
    issues = pack_issues(make_root(tmp_path, changes))
    assert [(i.code, i.path) for i in issues] == [("L014", CHECKS_PATH), ("L005", f"{PACK_DIR}/templates/bad name.json")]


def test_the_catalogues_issues_come_sorted_by_path_not_by_the_order_the_packs_were_read(tmp_path):
    # the L005 of demo.zeta is found before the L013 of demo.picking, which sorts first
    catalogue = load_catalogue(make_content(tmp_path, {"skills/demo.zeta/tables/pick.csv": PICK}))
    assert [(i.code, i.path) for i in catalogue.issues] == [
        ("L013", f"{PACK_DIR}/tables/pick.csv"),
        ("L005", "skills/demo.zeta"),
        ("L013", "skills/demo.zeta/tables/pick.csv"),
    ]


OTHER_TEMPLATE = '{"$id": "art-contract:other_result.v1"}'


def test_the_schema_ids_of_a_pack_that_l013_puts_out_are_not_in_the_catalogue(tmp_path):
    changes = {**second_pack("demo.other"), "skills/demo.other/templates/pick_result.schema.json": OTHER_TEMPLATE}
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.packs == {} and {i.code for i in catalogue.issues} == {"L013"}
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1"})


def test_the_schema_ids_of_a_pack_that_l014_puts_out_are_not_in_the_catalogue(tmp_path):
    changes = {
        **second_pack("demo.other", table="other.csv", checks=CHECKS),
        "skills/demo.other/templates/pick_result.schema.json": OTHER_TEMPLATE,
    }
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.packs == {} and {i.code for i in catalogue.issues} == {"L014"}
    assert catalogue.schema_ids == frozenset({"tabular.v1", "method_choice.v1"})


def test_names_where_an_underscore_meets_a_letter_are_visited_in_code_point_order(tmp_path):
    # NTFS lists names case-insensitively, so "aa" comes before "a_b" there; code-point order puts "a_b" first.
    changes = {
        **another_cookbook("aa", "x"),
        **another_cookbook("a_b", "x"),
        **another_cookbook("demo", "aa"),
        **another_cookbook("demo", "a_b"),
        **second_pack("demo.aa", table="aa.csv"),
        **second_pack("demo.a_b", table="a_b.csv"),
    }
    catalogue = load_catalogue(make_content(tmp_path, changes))
    assert catalogue.issues == ()
    assert list(catalogue.cookbooks) == ["a_b.x", "aa.x", "demo.a_b", "demo.aa", "demo.pick_method"]
    assert list(catalogue.packs) == ["demo.a_b", "demo.aa", PACK]
    assert list(catalogue.tables) == ["a_b.csv", "aa.csv", "pick.csv"]


def test_the_other_packs_in_an_l013_message_are_listed_in_code_point_order(tmp_path):
    catalogue = load_catalogue(make_content(tmp_path, {**second_pack("demo.aa"), **second_pack("demo.a_b")}))
    message = next(i.message for i in catalogue.issues if i.path == f"{PACK_DIR}/tables/pick.csv")
    assert message == "table pick.csv is also in pack demo.a_b, demo.aa"


def test_a_table_is_parsed_from_the_bytes_the_pack_digest_hashed(tmp_path, monkeypatch):
    root = make_content(tmp_path)
    table_file = root / PACK_DIR / "tables" / "pick.csv"
    first = table_file.read_bytes()
    pack_digest = load_pack(root / PACK_DIR, root=root).digest
    reads: list[Path] = []
    real_read = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        data = real_read(self)
        if self == table_file:
            reads.append(self)
            if len(reads) > 1:                                  # the file changes between two reads
                return data.replace(b"quick_look", b"slow_look")
        return data

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    catalogue = load_catalogue(root)
    assert len(reads) == 1                                      # each table file is read once
    table = catalogue.tables["pick.csv"]
    assert table.digest == content_module.content_sha256(first, path="pick.csv")
    assert table.rows[0]["out.method"] == "quick_look" and b"slow_look" not in first
    assert all("slow_look" not in cell for row in table.rows for cell in row.values())
    assert catalogue.packs[PACK].digest == pack_digest and catalogue.issues == ()


# --- free steps name plan step ids (docs/contracts/M3a.md section 4.4; M3a Wave 2) -----------------------------------------


def free_spec(**fields) -> StepSpec:
    base = dict(id="extra", kind="free", agent="analyst")
    base.update(fields)
    return StepSpec.model_validate(base)


def test_a_free_step_names_a_dotted_plan_id_in_from_and_in_depends_on():
    step = free_spec(depends_on=["demo.basic.pick", "run.events"], inputs=[{"name": "choice", "from": "demo.basic.pick.choice"}])
    assert step.depends_on == ("demo.basic.pick", "run.events")
    assert step.inputs[0].from_ == "demo.basic.pick.choice"
    assert free_spec(depends_on=["pick"], inputs=[{"name": "events", "from": "run.events"}]).depends_on == ("pick",)


@pytest.mark.parametrize("fields,loc", [
    ({"depends_on": ["Bad.id"]}, ("depends_on", 0)),
    ({"depends_on": ["demo..pick"]}, ("depends_on", 0)),
    ({"inputs": [{"name": "x", "from": "pick"}]}, ("inputs", 0, "from")),
    ({"inputs": [{"name": "x", "from": "demo.Pick"}]}, ("inputs", 0, "from")),
])
def test_a_free_step_still_refuses_what_is_no_plan_id(fields, loc):
    with pytest.raises(ValidationError) as error:
        free_spec(**fields)
    assert [e["loc"] for e in error.value.errors()] == [loc]


@pytest.mark.parametrize("kind,extra", [("agent_task", {"agent": "analyst"}), ("tool", {"tool": "a.b"})])
def test_a_step_that_is_not_free_keeps_the_strict_patterns(kind, extra):
    for fields, loc, pattern in (
        ({"depends_on": ["demo.pick"]}, ("depends_on", 0), "^[a-z][a-z0-9_]*$"),
        ({"inputs": [{"name": "x", "from": "demo.pick.choice"}]}, ("inputs", 0, "from"), r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$"),
    ):
        with pytest.raises(ValidationError) as error:
            StepSpec.model_validate({"id": "s", "kind": kind, **extra, **fields})
        (only_error,) = error.value.errors()
        assert only_error["loc"] == loc and only_error["type"] == "string_pattern_mismatch"
        assert only_error["msg"] == f"String should match pattern '{pattern}'"
