"""Tests of the decision tables (docs/contracts/M3a.md section 2.7, M3-1): layout and cell errors with CSV file lines, the cell
grammar, evaluation, the goldens, the cross-check against the reference evaluator skills/_shared/decision_table.py on every row of
every shipped table, and contracts/golden/tables.v1.json. M5-3 adds docs/contracts/M5a.md 9.1 with Revision 16's rulings 4 and
18: `resolved`, `next_alternative` and the goldens' `expect.default_option`.

Every test is hermetic. Files are written as bytes, never with write_text: on Windows write_text turns LF into CRLF."""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib.util
import io
import json
import math
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.plan.content import ContentError, normalise_text
from ds_agents.plan.ir import MethodChoice
from ds_agents.plan.tables import (
    DecisionTable,
    TableError,
    evaluate_table,
    load_table,
    next_alternative,
    parse_cell,
    parse_table,
    resolved,
    run_goldens,
)

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "contracts" / "golden" / "tables.v1.json"
PACK = "demo.picking"
PATH = "skills/demo.picking/tables/base.csv"


def _load_reference():
    spec = importlib.util.spec_from_file_location(
        "ds_reference_decision_table", ROOT / "skills" / "_shared" / "decision_table.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


REF = _load_reference()


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def csv_text(header: list[str], rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


HEADER = ["rule_id", "profile.kind", "profile.n", "out.test", "out.tie", "out.options", "why_not", "source"]
ROWS = [
    ["small", "a", "<10", "t_small", "false", "*", "because small", "ref1"],
    ["tied", "b", "[10,20)", "t_tied", "true", "{x,y}", "two are equally good", "ref2"],
    ["default", "*", "*", "t_default", "false", "*", "fallback", "ref3"],
]
BASE = csv_text(HEADER, ROWS)


def table_of(text: str = BASE) -> DecisionTable:
    return parse_table(text, pack=PACK, path=PATH, digest=sha256(text))


def rows_with(row: int, column: str, value: str) -> list[list[str]]:
    rows = copy.deepcopy(ROWS)
    rows[row][HEADER.index(column)] = value
    return rows


def issues_of(text: str) -> list:
    with pytest.raises(ContentError) as error:
        table_of(text)
    return list(error.value.issues)


def assert_issues(text: str, expected: list[tuple[str, int, str]]) -> None:
    """The text is refused with exactly these (code, line, message fragment) issues, and no column."""
    issues = issues_of(text)
    assert sorted((i.code, i.line) for i in issues) == sorted((c, ln) for c, ln, _ in expected), issues
    for code, line, fragment in expected:
        assert any(i.code == code and i.line == line and fragment in i.message for i in issues), (expected, issues)
    assert all(i.path == PATH and i.column is None for i in issues)


# --- the base table ----------------------------------------------------------------------------------------------------------


def test_a_valid_table_keeps_its_columns_and_cells():
    table = table_of()
    assert (table.key, table.pack, table.path, table.digest) == ("base.csv", PACK, PATH, sha256(BASE))
    assert table.conditions == ("profile.kind", "profile.n")
    assert table.outputs == ("test", "tie", "options")
    assert [row["rule_id"] for row in table.rows] == ["small", "tied", "default"]
    assert table.rows[1] == dict(zip(HEADER, ROWS[1], strict=True)) and list(table.rows[1]) == HEADER


def test_cells_are_kept_stripped_as_the_reference_reads_them():
    text = csv_text(HEADER, [["small", "  a ", " <10", " t_small", "false", "*", " because small ", " ref1"], ROWS[2]])
    assert table_of(text).rows[0]["profile.kind"] == "a" and table_of(text).rows[0]["why_not"] == "because small"


def test_a_table_is_a_frozen_model_that_forbids_extra_fields():
    with pytest.raises(ValidationError):
        table_of().key = "x"
    with pytest.raises(ValidationError):
        DecisionTable(key="x.csv", pack=PACK, path=PATH, digest="0" * 64, conditions=(), outputs=(), rows=(), extra=1)


# --- L010 and L011 with CSV file lines ---------------------------------------------------------------------------------------


def test_an_empty_table_is_l010_on_line_1():
    for text in ("", "\n\n", "  \n,,\n"):
        assert_issues(text, [("L010", 1, "empty table")])


def test_a_header_without_rows_is_l010():
    assert_issues(csv_text(HEADER, []), [("L010", 1, "no data rows")])


def test_a_table_without_a_default_row_is_l010_at_the_last_row():
    assert_issues(csv_text(HEADER, ROWS[:2]), [("L010", 3, "the last row must be rule_id=default (got 'tied')")])
    assert_issues(csv_text(HEADER, ROWS[:1]), [("L010", 2, "the last row must be rule_id=default (got 'small')")])


def test_a_default_row_that_is_not_all_wildcards_is_l010():
    assert_issues(csv_text(HEADER, rows_with(2, "profile.n", "<5")), [("L010", 4, "the default row must be all wildcards")])


def test_a_last_row_that_is_all_wildcards_but_not_called_default_is_l010_twice():
    rows = rows_with(2, "rule_id", "other")
    assert_issues(
        csv_text(HEADER, rows),
        [("L010", 4, "the last row must be rule_id=default (got 'other')"), ("L010", 4, "all wildcards but not the default row")],
    )


def test_a_wildcard_row_before_the_end_is_unreachable_l010():
    rows = copy.deepcopy(ROWS)
    rows[0][1], rows[0][2] = "*", "*"
    assert_issues(csv_text(HEADER, rows), [("L010", 2, "all wildcards but not the default row")])


def test_the_first_column_must_be_rule_id():
    text = csv_text(["id", *HEADER[1:]], ROWS)
    issues = issues_of(text)
    assert any(i.code == "L010" and i.line == 1 and "the first column must be rule_id" in i.message for i in issues)


@pytest.mark.parametrize("missing", ["why_not", "source"])
def test_why_not_and_source_columns_are_required(missing):
    keep = [i for i, name in enumerate(HEADER) if name != missing]
    text = csv_text([HEADER[i] for i in keep], [[row[i] for i in keep] for row in ROWS])
    assert_issues(
        text, [("L010", 1, f"missing required column {missing}"), *[("L010", n, f"{missing} is empty") for n in (2, 3, 4)]]
    )


def test_there_must_be_a_condition_column_and_an_output_column():
    no_cond = csv_text(["rule_id", "out.test", "why_not", "source"], [["default", "t", "w", "s"]])
    assert_issues(no_cond, [("L010", 1, "no condition column")])
    no_out = csv_text(["rule_id", "profile.kind", "why_not", "source"], [["default", "*", "w", "s"]])
    assert_issues(no_out, [("L010", 1, "no output column")])


@pytest.mark.parametrize("column", ["kind", "profile.", ".kind", "profile..kind", "pro file.kind", "profile.9x"])
def test_a_condition_column_must_be_a_dotted_input_path(column):
    header = [column if name == "profile.kind" else name for name in HEADER]
    issues = issues_of(csv_text(header, ROWS))
    assert any(
        i.code == "L010" and i.line == 1 and f"condition column {column!r} is not a dotted input path" in i.message
        for i in issues
    )


def test_a_row_with_the_wrong_number_of_cells_is_l010_at_its_line():
    assert_issues(csv_text(HEADER, [ROWS[0] + ["extra"], *ROWS[1:]]), [("L010", 2, "row 1: 9 cells, header has 8")])
    assert_issues(csv_text(HEADER, [ROWS[0][:-1], *ROWS[1:]]), [("L010", 2, "row 1: 7 cells, header has 8")])


@pytest.mark.parametrize("rule_id", ["Bad-Id", "1abc", "has space", "", "Upper"])
def test_a_rule_id_must_match_the_pattern(rule_id):
    issues = issues_of(csv_text(HEADER, rows_with(0, "rule_id", rule_id)))
    assert any(i.code == "L010" and i.line == 2 and f"invalid rule_id {rule_id!r}" in i.message for i in issues)


def test_a_rule_id_must_be_unique():
    assert_issues(csv_text(HEADER, rows_with(1, "rule_id", "small")), [("L010", 3, "duplicate rule_id 'small'")])


def test_why_not_and_source_must_not_be_empty_on_any_row():
    assert_issues(csv_text(HEADER, rows_with(0, "why_not", "  ")), [("L010", 2, "why_not is empty")])
    assert_issues(csv_text(HEADER, rows_with(1, "source", "")), [("L010", 3, "source is empty")])
    assert_issues(csv_text(HEADER, rows_with(2, "why_not", "")), [("L010", 4, "why_not is empty")])


def test_a_tie_row_needs_options_of_at_least_two_alternatives():
    for options in ("*", "{x}", "x", "!{x,y}", "[1,2]", "<3"):
        assert_issues(csv_text(HEADER, rows_with(1, "out.options", options)), [("L010", 3, "a tie row needs out.options")])
    assert table_of(csv_text(HEADER, rows_with(1, "out.options", "{x,y,z}"))).rows[1]["out.options"] == "{x,y,z}"


def test_tie_is_read_without_regard_to_case_and_a_non_tie_row_may_hold_any_options():
    assert_issues(csv_text(HEADER, rows_with(1, "out.options", "*")), [("L010", 3, "a tie row needs out.options")])
    table_of(csv_text(HEADER, rows_with(0, "out.options", "{x}")))  # tie is false: not checked
    inputs = {"profile": {"kind": "b", "n": 12}}
    for spelling in ("True", " TRUE ", "tRuE"):
        assert evaluate_table(table_of(csv_text(HEADER, rows_with(1, "out.tie", spelling))), inputs)["tie"] is True
    for spelling in ("yes", "1", "false", "t"):
        assert evaluate_table(table_of(csv_text(HEADER, rows_with(1, "out.tie", spelling))), inputs)["tie"] is False


@pytest.mark.parametrize("options", ["{x,$y}", "{}", "{ , }", "@", "{x,y"])
def test_options_that_do_not_parse_are_l011(options):
    assert_issues(csv_text(HEADER, rows_with(1, "out.options", options)), [("L011", 3, "out.options")])


@pytest.mark.parametrize(
    "cell,fragment",
    [
        ("", "empty condition cell"),
        ("   ", "empty condition cell"),
        ("{}", "empty set"),
        ("!{ }", "empty set"),
        ("{,}", "empty set"),
        ("[5,1]", "lower bound above upper bound"),
        ("(2,1]", "lower bound above upper bound"),
        ("$x", "not a literal"),
        ("a b", "not a literal"),
        ("@", "not a literal"),
        ("{a,$b}", "not a literal"),
        ("<abc>", "not a literal"),
        ("1,5", "not a literal"),
        ("<", "not a literal"),
        ("[1,2", "not a literal"),
        ("12abc", "not a literal"),
        ("-", "not a literal"),
    ],
)
def test_a_condition_cell_that_does_not_parse_is_l011_at_its_row(cell, fragment):
    text = csv_text(HEADER, rows_with(1, "profile.n", cell))
    assert_issues(text, [("L011", 3, fragment)])
    issue = issues_of(text)[0]
    assert "row 2 (tied), column profile.n" in issue.message


def test_every_cell_and_row_problem_is_reported_not_just_the_first():
    rows = copy.deepcopy(ROWS)
    rows[0][2], rows[1][2], rows[1][6] = "{}", "[3,1]", ""
    rows[2][0] = "last"
    issues = issues_of(csv_text(HEADER, rows))
    assert sorted((i.code, i.line) for i in issues) == [("L010", 3), ("L010", 4), ("L010", 4), ("L011", 2), ("L011", 3)]


def test_blank_lines_are_skipped_but_every_line_number_is_a_file_line():
    lines = BASE.split("\n")
    text = "\n".join([lines[0], "", "", lines[1], "", lines[2].replace("[10,20)", "[20,10)"), lines[3], ""])
    assert [n for n, line in enumerate(text.split("\n"), start=1) if "[20,10)" in line] == [6]
    assert_issues(text, [("L011", 6, "lower bound above upper bound")])
    assert_issues("\n\n" + csv_text(HEADER, rows_with(0, "why_not", "")), [("L010", 4, "why_not is empty")])


def test_a_quoted_cell_spanning_lines_moves_the_lines_of_later_rows():
    rows = rows_with(0, "why_not", "line one\nline two\nline three")
    rows[1][2] = "[9,3]"
    text = csv_text(HEADER, rows)
    assert text.split("\n")[4].startswith("tied,")
    assert_issues(text, [("L011", 5, "lower bound above upper bound")])


def test_a_cell_with_a_quoted_comma_and_quote_is_one_cell():
    rows = rows_with(0, "why_not", 'he said "no", twice')
    table = table_of(csv_text(HEADER, rows))
    assert table.rows[0]["why_not"] == 'he said "no", twice'


def test_text_that_is_not_csv_is_l010_not_a_csv_error():
    huge = csv_text(HEADER, rows_with(0, "why_not", "x" * 200_000))
    issues = issues_of(huge)
    assert [(i.code, i.line) for i in issues] == [("L010", 2)] and "CSV" in issues[0].message


INVALID = {
    "no-default": csv_text(HEADER, ROWS[:2]),
    "default-not-wildcard": csv_text(HEADER, rows_with(2, "profile.n", "<5")),
    "last-wildcards-but-not-default": csv_text(HEADER, rows_with(2, "rule_id", "other")),
    "wildcard-before-the-end": csv_text(HEADER, [["w", "*", "*", "t", "false", "*", "w", "s"], *ROWS]),
    "first-column": csv_text(["id", *HEADER[1:]], ROWS),
    "no-why-not": csv_text(
        [h for h in HEADER if h != "why_not"], [[c for c, h in zip(r, HEADER, strict=True) if h != "why_not"] for r in ROWS]
    ),
    "no-condition": csv_text(["rule_id", "out.test", "why_not", "source"], [["default", "t", "w", "s"]]),
    "no-output": csv_text(["rule_id", "profile.kind", "why_not", "source"], [["default", "*", "w", "s"]]),
    "column-not-a-path": csv_text([("kind" if h == "profile.kind" else h) for h in HEADER], ROWS),
    "cells-count": csv_text(HEADER, [ROWS[0] + ["extra"], *ROWS[1:]]),
    "bad-rule-id": csv_text(HEADER, rows_with(0, "rule_id", "Bad-Id")),
    "duplicate-rule-id": csv_text(HEADER, rows_with(1, "rule_id", "small")),
    "empty-why-not": csv_text(HEADER, rows_with(0, "why_not", " ")),
    "empty-source": csv_text(HEADER, rows_with(1, "source", "")),
    "tie-without-options": csv_text(HEADER, rows_with(1, "out.options", "{x}")),
    "tie-bad-options": csv_text(HEADER, rows_with(1, "out.options", "{x,$y}")),
    "bad-cell": csv_text(HEADER, rows_with(1, "profile.n", "[5,1]")),
    "no-rows": csv_text(HEADER, []),
    "several": csv_text(HEADER, [[*ROWS[0][:2], "{}", *ROWS[0][3:]], [*ROWS[1][:6], "", ROWS[1][7]], ["last", *ROWS[2][1:]]]),
}


@pytest.mark.parametrize("name", list(INVALID))
def test_the_issues_are_the_references_errors_in_the_references_words(name):
    text = INVALID[name]
    errors = REF.DecisionTable.from_text(text, name="base.csv", digest=sha256(text)).validate()
    assert errors and sorted(i.message for i in issues_of(text)) == sorted(errors)
    assert {i.code for i in issues_of(text)} <= {"L010", "L011"}


def test_an_empty_table_is_the_references_empty_table_error():
    with pytest.raises(REF.TableError) as reference:
        REF.DecisionTable.from_text("", name="base.csv")
    assert [i.message for i in issues_of("")] == [str(reference.value)]


# --- the cell grammar, against the reference ---------------------------------------------------------------------------------

CELLS = [
    "*",
    " * ",
    "null",
    "true",
    "false",
    "12",
    "-3.5",
    "inf",
    "-inf",
    ".5",
    "5.",
    "abc",
    "a.b/c+d-e",
    "{a,b,c}",
    "!{a,b}",
    "{1,2.5,null,true}",
    "{ a , b }",
    "!{x}",
    "[1,5]",
    "(1,5)",
    "[1,5)",
    "(1,5]",
    "[-inf,0]",
    "( -3 , inf )",
    "[0,0]",
    "<5",
    "<=5",
    ">5",
    ">=5",
    "!=5",
    "!=abc",
    "< 5",
    ">= 2.5",
    "!=null",
    "!=true",
    "<abc",
    "<=null",
    "",
    "  ",
    "{}",
    "!{}",
    "[5,1]",
    "[1,2",
    "(1;2)",
    "$x",
    "a b",
    "@",
    "12abc",
    "-",
    "1,5",
    "<",
    "{a,$b}",
    "*x",
    "**",
    "!*",
    "[inf,inf]",
    "[ inf , 1 ]",
    "True",
    "NULL",
    "Null",
    "1e5",
    "+5",
    "0x10",
    "é",
    "á",
]


@pytest.mark.parametrize("cell", CELLS)
def test_parse_cell_accepts_and_refuses_exactly_what_the_reference_does(cell):
    try:
        expected = REF.parse_cell(cell)
    except REF.TableError as error:
        with pytest.raises(TableError) as raised:
            parse_cell(cell)
        assert str(raised.value) == str(error)
        return
    ours = parse_cell(cell)
    assert (ours.kind, ours.text, ours.value, ours.op, ours.lo, ours.hi, ours.lo_inc, ours.hi_inc) == (
        expected.kind,
        expected.text,
        expected.value,
        expected.op,
        expected.lo,
        expected.hi,
        expected.lo_inc,
        expected.hi_inc,
    )


INPUTS = [
    None,
    True,
    False,
    0,
    1,
    -1,
    5,
    5.0,
    4.9999999999,
    5.000000001,
    1e9,
    -1e9,
    0.5,
    "a",
    "abc",
    "A",
    "b",
    "",
    "null",
    "true",
    "inf",
    float("inf"),
    float("-inf"),
    float("nan"),
    [],
    [1],
    {},
    {"k": 1},
]


def _parses(cell: str) -> bool:
    try:
        REF.parse_cell(cell)
    except REF.TableError:
        return False
    return True


@pytest.mark.parametrize("cell", [c for c in CELLS if _parses(c)])
def test_a_cell_matches_the_same_inputs_as_the_reference(cell):
    ours, reference = parse_cell(cell), REF.parse_cell(cell)
    for present in (True, False):
        for value in INPUTS:
            assert ours.matches(present, value) == reference.matches(present, value), (cell, present, value)


def test_only_a_wildcard_matches_a_missing_input():
    table = table_of()
    assert evaluate_table(table, {})["rule_id"] == "default"
    assert evaluate_table(table, {"profile": {"kind": None, "n": None}})["rule_id"] == "default"


# --- evaluation --------------------------------------------------------------------------------------------------------------


def test_the_record_has_the_reference_fields_and_values():
    table = table_of()
    record = evaluate_table(table, {"profile": {"kind": "b", "n": 12}})
    assert list(record) == [
        "table",
        "digest",
        "rule_id",
        "selected",
        "alternatives",
        "rule_or_rationale",
        "why_not",
        "source",
        "tie",
        "options",
        "missing_inputs",
    ]
    assert record == {
        "table": "base.csv",
        "digest": sha256(BASE),
        "rule_id": "tied",
        "selected": {"test": "t_tied", "tie": "true", "options": "{x,y}"},
        "alternatives": [{"rule_id": "default", "test": "t_default", "tie": "false", "options": "*"}],
        "rule_or_rationale": f"table:base.csv@{sha256(BASE)[:12]}#tied",
        "why_not": "two are equally good",
        "source": "ref2",
        "tie": True,
        "options": ["x", "y"],
        "missing_inputs": [],
    }


def test_the_first_matching_row_wins_and_every_later_match_is_an_alternative_in_file_order():
    rows = [
        ["first", "a", "*", "t1", "false", "*", "w", "s"],
        ["second", "a", "<10", "t2", "false", "*", "w", "s"],
        ["third", "*", ">100", "t3", "false", "*", "w", "s"],
        ["default", "*", "*", "t4", "false", "*", "w", "s"],
    ]
    table = table_of(csv_text(HEADER, rows))
    record = evaluate_table(table, {"profile": {"kind": "a", "n": 5}})
    assert record["rule_id"] == "first" and [a["rule_id"] for a in record["alternatives"]] == ["second", "default"]
    record = evaluate_table(table, {"profile": {"kind": "a", "n": 500}})
    assert [a["rule_id"] for a in record["alternatives"]] == ["third", "default"]
    assert evaluate_table(table, {"profile": {"kind": "z", "n": 1}})["rule_id"] == "default"


def test_missing_inputs_lists_every_condition_column_whose_path_is_absent_and_null_is_present():
    table = table_of()
    assert evaluate_table(table, {})["missing_inputs"] == ["profile.kind", "profile.n"]
    assert evaluate_table(table, {"profile": {"kind": None}})["missing_inputs"] == ["profile.n"]
    assert evaluate_table(table, {"profile": 5})["missing_inputs"] == ["profile.kind", "profile.n"]
    assert evaluate_table(table, {"profile": {"kind": "a", "n": 1}, "extra": 1})["missing_inputs"] == []


def test_a_tie_reports_its_options_and_a_number_option_is_a_float_text_as_in_the_reference():
    rows = rows_with(1, "out.options", "{1,2,x}")
    table = table_of(csv_text(HEADER, rows))
    assert evaluate_table(table, {"profile": {"kind": "b", "n": 15}})["options"] == ["1.0", "2.0", "x"]
    assert evaluate_table(table, {"profile": {"kind": "a", "n": 5}})["options"] == [] and not evaluate_table(table, {})["tie"]


def test_a_nested_input_may_be_any_mapping():
    table = table_of()
    from types import MappingProxyType

    assert evaluate_table(table, MappingProxyType({"profile": MappingProxyType({"kind": "a", "n": 1})}))["rule_id"] == "small"


def test_a_hand_built_table_without_a_default_row_raises_when_nothing_matches():
    table = table_of().model_copy(update={"rows": table_of().rows[:2]})
    with pytest.raises(TableError, match="no row matched"):
        evaluate_table(table, {})


def test_a_hand_built_table_with_a_bad_cell_raises_a_table_error():
    rows = (*table_of().rows[:1], {**table_of().rows[1], "profile.n": "{}"}, table_of().rows[2])
    with pytest.raises(TableError, match="empty set"):
        evaluate_table(table_of().model_copy(update={"rows": rows}), {})


BASE_INPUTS = [
    {},
    {"profile": {"kind": "a", "n": 3}},
    {"profile": {"kind": "a", "n": 10}},
    {"profile": {"kind": "b", "n": 10}},
    {"profile": {"kind": "b", "n": 20}},
    {"profile": {"kind": "b", "n": 19.999999999999}},
    {"profile": {"kind": "b", "n": "12"}},
    {"profile": {"kind": "A", "n": 1}},
    {"profile": {"kind": True, "n": True}},
    {"profile": {"kind": None, "n": None}},
    {"profile": {"kind": "a"}},
    {"profile": {"n": 5}},
    {"profile": [1]},
    {"other": 1},
    {"profile": {"kind": "b", "n": float("inf")}},
    {"profile": {"kind": "b", "n": float("nan")}},
    {"profile": {"kind": "b", "n": 9.9999999999}},
    {"profile": {"kind": "b", "n": 10.0000000001}},
]


@pytest.mark.parametrize("inputs", BASE_INPUTS)
def test_the_base_table_evaluates_like_the_reference(inputs):
    reference = REF.DecisionTable.from_text(BASE, name="base.csv", digest=sha256(BASE))
    assert reference.validate() == []
    assert evaluate_table(table_of(), inputs) == reference.evaluate(inputs)


# --- digests, files and the three differences from the reference ------------------------------------------------------------


def write_table(root: Path, text: str, name: str = "base.csv", pack: str = PACK) -> Path:
    path = root / "skills" / pack / "tables" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def test_load_table_digests_the_normalised_bytes_so_crlf_and_lf_agree(tmp_path):
    """Only `load_table`'s digest is asserted (contract 2.7, L-33): how the reference's `DecisionTable.load` hashes is not."""
    lf = load_table(write_table(tmp_path / "lf", BASE), root=tmp_path / "lf", pack=PACK)
    crlf_path = write_table(tmp_path / "crlf", BASE.replace("\n", "\r\n"))
    assert b"\r\n" in crlf_path.read_bytes()
    crlf = load_table(crlf_path, root=tmp_path / "crlf", pack=PACK)
    assert crlf == lf and lf.digest == crlf.digest == sha256(BASE)
    record = evaluate_table(crlf, {"profile": {"kind": "b", "n": 12}})
    assert record["digest"] == sha256(BASE)
    assert record["rule_or_rationale"].startswith(f"table:base.csv@{sha256(BASE)[:12]}#")


def test_load_table_refuses_a_bom_a_lone_cr_bad_utf8_and_text_that_is_not_nfc(tmp_path):
    cases = [
        (b"\xef\xbb\xbf" + BASE.encode(), 1, "byte order mark"),
        (BASE.replace("ref1", "re\rf1").encode(), 2, "carriage return"),
        (BASE.replace("ref1", "re\xe9f1").encode("latin-1"), 2, "not valid UTF-8"),
        (BASE.replace("because small", "caf\u0065\u0301").encode(), 2, "NFC"),
    ]
    path = tmp_path / "skills" / PACK / "tables" / "base.csv"
    path.parent.mkdir(parents=True)
    for data, line, fragment in cases:
        path.write_bytes(data)
        with pytest.raises(ContentError) as error:
            load_table(path, root=tmp_path, pack=PACK)
        assert [(i.code, i.path, i.line) for i in error.value.issues] == [("L001", PATH, line)], fragment
        assert fragment in error.value.issues[0].message


def test_load_table_reports_table_issues_with_the_files_relative_path(tmp_path):
    path = write_table(tmp_path, csv_text(HEADER, ROWS[:2]))
    with pytest.raises(ContentError) as error:
        load_table(path, root=tmp_path, pack=PACK)
    assert [(i.code, i.path, i.line) for i in error.value.issues] == [("L010", PATH, 3)]


def test_load_table_wants_the_path_skills_pack_tables_file_csv(tmp_path):
    for rel in (
        "tables/base.csv",
        f"skills/{PACK}/base.csv",
        "skills/other.pack/tables/base.csv",
        f"skills/{PACK}/tables/base.txt",
        f"skills/{PACK}/tables/sub/base.csv",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(BASE.encode())
        with pytest.raises(ContentError) as error:
            load_table(path, root=tmp_path, pack=PACK)
        assert [i.code for i in error.value.issues] == ["L005"], rel
    with pytest.raises(ContentError) as error:
        load_table(tmp_path / "elsewhere.csv", root=tmp_path / "root", pack=PACK)
    assert error.value.issues[0].code == "L005"


def test_load_table_refuses_a_symbolic_link(tmp_path, monkeypatch):
    path = write_table(tmp_path, BASE)
    real = Path.is_symlink
    for link in (path, path.parent):
        monkeypatch.setattr(Path, "is_symlink", lambda self, link=link: self == link or real(self))
        with pytest.raises(ContentError) as error:
            load_table(path, root=tmp_path, pack=PACK)
        assert error.value.issues[0].code == "L005" and "symbolic links" in error.value.issues[0].message
    monkeypatch.undo()
    assert load_table(path, root=tmp_path, pack=PACK).key == "base.csv"


def test_a_missing_table_file_is_an_os_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_table(tmp_path / "skills" / PACK / "tables" / "gone.csv", root=tmp_path, pack=PACK)


# --- goldens -----------------------------------------------------------------------------------------------------------------

GOLDEN_FILE = {
    "table": "base.csv",
    "cases": [
        {
            "name": "small",
            "given": {"profile": {"kind": "a", "n": 5}},
            "expect": {"rule_id": "small", "out.test": "t_small", "tie": False},
        },
        {
            "name": "tie",
            "given": {"profile": {"kind": "b", "n": 12}},
            "expect": {"rule_id": "tied", "tie": True, "options": ["y", "x"], "missing_inputs": []},
        },
        {"name": "fallback", "given": {}, "expect": {"rule_id": "default", "missing_inputs": ["profile.n", "profile.kind"]}},
    ],
}


def test_run_goldens_returns_nothing_when_every_case_passes():
    assert run_goldens(table_of(), GOLDEN_FILE) == ()


def test_run_goldens_reports_each_failure_in_the_references_words():
    golden = copy.deepcopy(GOLDEN_FILE)
    golden["table"] = "other.csv"
    golden["cases"][0]["expect"] = {"rule_id": "tied", "out.test": "zzz", "tie": True}
    golden["cases"][1]["expect"] = {"options": ["x"], "missing_inputs": ["profile.n"], "bogus": 1, "out.nothing": "x"}
    failures = run_goldens(table_of(), golden)
    assert isinstance(failures, tuple)
    assert failures == (
        "golden file names table 'other.csv', not 'base.csv'",
        "small: rule_id = 'small', expected 'tied' (rule small)",
        "small: out.test = 't_small', expected 'zzz' (rule small)",
        "small: tie = False, expected True (rule small)",
        "tie: options = ['x', 'y'], expected ['x'] (rule tied)",
        "tie: missing_inputs = [], expected ['profile.n'] (rule tied)",
        "tie: unknown expectation key 'bogus'",
        "tie: out.nothing = None, expected 'x' (rule tied)",
    )


def test_run_goldens_names_a_case_without_a_given_and_tolerates_a_golden_without_cases():
    assert run_goldens(table_of(), {"table": "base.csv", "cases": [{"name": "broken", "expect": {}}]}) == (
        "broken: the case has no `given`",
    )
    assert run_goldens(table_of(), {"table": "base.csv"}) == ()
    assert run_goldens(table_of(), {"cases": []}) == ("golden file names table None, not 'base.csv'",)


SHIPPED_TABLES = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "skills").glob("*/tables/*.csv"))


def shipped(rel: str) -> DecisionTable:
    return load_table(ROOT / rel, root=ROOT, pack=rel.split("/")[1])


def test_the_shipped_tables_are_the_ones_this_test_expects():
    assert len(SHIPPED_TABLES) >= 3 and all(rel.count("/") == 3 for rel in SHIPPED_TABLES)


@pytest.mark.parametrize("rel", SHIPPED_TABLES)
def test_every_shipped_table_passes_its_golden_file_through_tables_py(rel):
    table = shipped(rel)
    golden_path = ROOT / rel.replace(".csv", ".golden.json")
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    assert golden["table"] == table.key and len(golden["cases"]) >= 3
    assert run_goldens(table, golden) == ()


# --- the reference evaluator on every row of every shipped table -------------------------------------------------------------


def reference_of(rel: str):
    text = normalise_text((ROOT / rel).read_bytes(), path=rel, require_nfc=True)
    key = rel.rsplit("/", 1)[1]
    digest = sha256(text)
    return REF.DecisionTable.from_text(text, name=key, digest=digest), digest


def nested(values: dict[str, object]) -> dict:
    out: dict = {}
    for path, value in values.items():
        node = out
        *head, last = path.split(".")
        for part in head:
            node = node.setdefault(part, {})
        node[last] = value
    return out


def a_value_that_matches(cond) -> list[object]:
    """Inputs the reference's own cell would match (the first is the plain one), for the row-by-row cross-check."""
    kind = cond.kind
    if kind == "eq":
        return [cond.value, *([int(cond.value)] if isinstance(cond.value, float) and cond.value.is_integer() else [])]
    if kind == "in":
        return [cond.value[0], cond.value[-1]]
    if kind == "notin":
        return ["zzz_not_in_the_set", 12345]
    if kind == "range":
        lo, hi = (cond.lo, cond.hi)
        if math.isinf(lo) and math.isinf(hi):
            return [0, 1e9]
        if math.isinf(lo):
            return [hi - 1, hi if cond.hi_inc else hi - 0.5]
        if math.isinf(hi):
            return [lo + 1, lo if cond.lo_inc else lo + 0.5]
        return [(lo + hi) / 2, lo if cond.lo_inc else lo + (hi - lo) / 4, hi if cond.hi_inc else hi - (hi - lo) / 4]
    if kind == "cmp":
        v = cond.value
        if cond.op == "!=":
            return ["zzz_other"] if isinstance(v, str | type(None)) else ([not v] if isinstance(v, bool) else [v + 1])
        return [
            {"<": v - 1, "<=": v, ">": v + 1, ">=": v}[cond.op],
            {"<": v - 100, "<=": v - 1, ">": v + 100, ">=": v + 1}[cond.op],
        ]
    return [7]  # a wildcard: any value


PERTURBATIONS = [None, "zzz_other", True, False, 0, 1e9, -1e9, 3.5, "", float("inf")]


def row_inputs(ref_table, row) -> list[dict]:
    """The inputs that make `row` match, then each column absent, null, or replaced by something else."""
    columns = ref_table.cond_columns
    matching = {col: a_value_that_matches(row.conds[col]) for col in columns}
    base = {col: values[0] for col, values in matching.items()}
    variants = [base, {col: values[-1] for col, values in matching.items()}, {}]
    variants += [{c: v for c, v in base.items() if c != col} for col in columns]  # one column missing
    for col in columns:
        variants += [{**base, col: other} for other in [*matching[col][1:], *PERTURBATIONS]]
    seen, out = set(), []
    for variant in variants:
        marker = json.dumps(variant, sort_keys=True, default=repr)
        if marker not in seen:
            seen.add(marker)
            out.append(nested(variant))
    return out


@pytest.mark.parametrize("rel", SHIPPED_TABLES)
def test_tables_py_gives_the_references_record_on_every_row_of_every_shipped_table(rel):
    reference, digest = reference_of(rel)
    assert reference.validate() == []
    table = shipped(rel)
    assert table.digest == digest and table.key == reference.name
    assert list(table.conditions) == reference.cond_columns and [f"out.{o}" for o in table.outputs] == reference.out_columns
    assert [row["rule_id"] for row in table.rows] == [row.rule_id for row in reference.rows]
    checked = 0
    for row in reference.rows:
        for inputs in row_inputs(reference, row):
            expected = reference.evaluate(inputs)
            assert evaluate_table(table, inputs) == expected, (rel, row.rule_id, inputs)
            checked += 1
    assert checked >= 10 * len(reference.rows)
    reached = {reference.evaluate(inputs)["rule_id"] for row in reference.rows for inputs in row_inputs(reference, row)}
    assert "default" in reached and len(reached) >= len(reference.rows) - 2  # the inputs reach the rows: not vacuous


@pytest.mark.parametrize("rel", SHIPPED_TABLES)
def test_a_shipped_tables_cells_parse_to_what_the_reference_parses(rel):
    reference, _ = reference_of(rel)
    table = shipped(rel)
    for ref_row, row in zip(reference.rows, table.rows, strict=True):
        for column in reference.cond_columns:
            assert row[column] == ref_row.conds[column].text or row[column].strip() == ref_row.conds[column].text
            ours, theirs = parse_cell(row[column]), ref_row.conds[column]
            assert (ours.kind, ours.value, ours.op, ours.lo, ours.hi) == (
                theirs.kind,
                theirs.value,
                theirs.op,
                theirs.lo,
                theirs.hi,
            )
        assert {f"out.{k}": v for k, v in ref_row.outs.items()} == {f"out.{o}": row[f"out.{o}"] for o in table.outputs}
        assert (row["why_not"], row["source"]) == (ref_row.why_not, ref_row.source)


# --- contracts/golden/tables.v1.json -----------------------------------------------------------------------------------------


def golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_the_tables_golden_is_what_the_contract_says_it_is():
    data = golden()
    assert "docs/contracts/M3a.md" in data["source"]
    assert len(data["tables"]) >= 2 and len(data["invalid"]) >= 5
    assert sum(len(t["cases"]) for t in data["tables"]) >= 12


def test_every_golden_table_digests_parses_and_evaluates_as_recorded(tmp_path):
    for entry in golden()["tables"]:
        text = entry["text"]
        assert "\r" not in text and entry["digest"] == sha256(text)  # recomputed here, not by tables.py
        table = parse_table(text, pack=entry["pack"], path=entry["path"], digest=entry["digest"])
        assert (table.key, list(table.conditions), list(table.outputs)) == (entry["key"], entry["conditions"], entry["outputs"])
        for case in entry["cases"]:
            assert evaluate_table(table, case["inputs"]) == case["record"], (entry["key"], case["name"])
            assert (
                case["record"]["rule_or_rationale"] == f"table:{entry['key']}@{entry['digest'][:12]}#{case['record']['rule_id']}"
            )
        crlf = write_table(tmp_path / entry["key"], text.replace("\n", "\r\n"), name=entry["key"], pack=entry["pack"])
        loaded = load_table(crlf, root=tmp_path / entry["key"], pack=entry["pack"])
        assert loaded.digest == entry["digest"]
        for case in entry["cases"]:
            assert evaluate_table(loaded, case["inputs"]) == case["record"]


def test_the_golden_records_are_the_references_on_the_normalised_text():
    for entry in golden()["tables"]:
        reference = REF.DecisionTable.from_text(entry["text"], name=entry["key"], digest=entry["digest"])
        assert reference.validate() == []
        for case in entry["cases"]:
            assert reference.evaluate(case["inputs"]) == case["record"]


def test_every_invalid_golden_table_gives_its_issues(tmp_path):
    for entry in golden()["invalid"]:
        with pytest.raises(ContentError) as error:
            parse_table(entry["text"], pack=PACK, path=PATH, digest=sha256(entry["text"]))
        got = sorted((i.code, i.line) for i in error.value.issues)
        assert got == sorted((i["code"], i["line"]) for i in entry["issues"]), entry["name"]
        for want in entry["issues"]:
            assert any(
                i.code == want["code"] and i.line == want["line"] and want["contains"] in i.message for i in error.value.issues
            )


# --- M5a 9.1 (M5-3): resolved, next_alternative, expect.default_option (Revision 16 rulings 4 and 18) ---------------------------

SELECTOR = "skills/stats.test_selection/tables/test_selector.csv"
DB = "skills/db.selection/tables/db_selection.csv"
GATE = "gate_" + "0123456789ABCDEFGHJKMNPQRS"
FORMS = {"llm": "llm:method.select@" + "0a" * 32, "owner": f"owner:{GATE}", "timeout_default": f"timeout_default:{GATE}"}


def arms(kind: str, groups: int, paired: bool, **profile: object) -> dict:
    """test_selector's inputs for an outcome of `kind` in `groups` arms."""
    return {"profile": {"outcome": {"type": kind}, **profile}, "design": {"groups": groups, "paired": paired}}


def choice_of(rel: str, inputs: dict, rule_id: str) -> MethodChoice:
    """The record a run gets from shipped table `rel` for `inputs`, checked to come from row `rule_id`."""
    table = shipped(rel)
    record = evaluate_table(table, inputs)
    assert record["rule_id"] == rule_id
    return MethodChoice(**record, choice_id=f"demo.select:{table.key}", inputs=inputs, decided_by="table")


def test_resolved_sets_the_one_selected_key_valued_tie_and_keeps_every_other_field():
    for rel, key, option in ((SELECTOR, "test", "mann_whitney_u"), (DB, "engine", "duckdb")):
        tie = choice_of(rel, {}, "default")
        assert [k for k, v in tie.selected.items() if v == "tie"] == [key]
        for decided_by, rationale in FORMS.items():
            out = resolved(tie, chosen=option, decided_by=decided_by, rationale=rationale)
            assert out.selected == {**tie.selected, key: option}
            assert (out.chosen, out.decided_by, out.rule_or_rationale) == (option, decided_by, rationale)
            moved = {"selected", "chosen", "decided_by", "rule_or_rationale"}
            assert out.model_dump(exclude=moved) == tie.model_dump(exclude=moved)


@pytest.mark.parametrize("decided_by", sorted(FORMS))
@pytest.mark.parametrize("rationale", ["x", "because n is small", "owner:123456789", "llm:method.select@" + "0A" * 32,
                                       *FORMS.values()])
def test_resolved_refuses_a_rationale_outside_the_form_of_its_decided_by(decided_by, rationale):
    tie = choice_of(SELECTOR, {}, "default")
    if rationale == FORMS[decided_by]:
        assert resolved(tie, chosen="welch_t", decided_by=decided_by, rationale=rationale).decided_by == decided_by
        return
    with pytest.raises(ValueError):
        resolved(tie, chosen="welch_t", decided_by=decided_by, rationale=rationale)


@pytest.mark.parametrize("decided_by", ["table", "replan", "auto:x"])
def test_resolved_refuses_a_decided_by_other_than_llm_owner_and_timeout_default(decided_by):
    with pytest.raises(ValueError):
        resolved(choice_of(SELECTOR, {}, "default"), chosen="welch_t", decided_by=decided_by, rationale=FORMS["owner"])


def test_resolved_refuses_a_record_that_is_no_tie_and_a_choice_outside_the_options():
    bin2 = choice_of(SELECTOR, arms("binary", 2, False, min_expected_count=10), "bin2")
    with pytest.raises(ValueError):
        resolved(bin2, chosen="fisher_exact", decided_by="owner", rationale=FORMS["owner"])
    with pytest.raises(ValueError):
        resolved(choice_of(SELECTOR, {}, "default"), chosen="student_t", decided_by="owner", rationale=FORMS["owner"])


@pytest.mark.parametrize("selected", [{"test": "z_test", "tie": "true"}, {"test": "tie", "engine": "tie", "tie": "true"}],
                         ids=["no_tie_key", "two_tie_keys"])
def test_resolved_refuses_a_record_without_exactly_one_key_valued_tie(selected):
    tie = choice_of(SELECTOR, {}, "default")
    odd = MethodChoice.model_validate({**tie.model_dump(mode="json"), "selected": selected})
    with pytest.raises(ValueError):
        resolved(odd, chosen="welch_t", decided_by="owner", rationale=FORMS["owner"])


NEXT = [  # 9.1's goldens on the shipped rows: (inputs, the row, the fallback it gives or None)
    (arms("binary", 2, False, min_expected_count=10), "bin2", "fisher_exact"),
    (arms("continuous", 2, False, n_min=20, skew_severe=True), "cont2_small_skew", "brunner_munzel_studentized_permutation"),
    (arms("continuous", 2, True, n_min=20, skew_severe=True), "cont2_paired_small_skew", None),
    (arms("continuous", 2, False, n_min=5, skew_severe=True), "cont2_tiny_skew", None),
    (arms("ordinal", 2, False, n_min=5), "ord2_small", None),
    (arms("binary", 2, False, min_expected_count=3), "bin2_sparse", None),        # ruling 18: its fallback is `none`
    (arms("continuous", 1, False), "cont1", None),                                 # a row whose fallback is `*`
]


@pytest.mark.parametrize(("inputs", "rule_id", "fallback"), NEXT, ids=[rule for _, rule, _ in NEXT])
def test_next_alternative_gives_the_selected_rows_own_fallback_and_never_a_more_general_row(inputs, rule_id, fallback):
    record = choice_of(SELECTOR, inputs, rule_id)
    expected = None if fallback is None else {**record.selected, "rule_id": rule_id, "test": fallback}
    assert next_alternative(record) == expected


def test_next_alternative_of_every_shipped_tie_row_is_none():
    seen = 0
    for rel in SHIPPED_TABLES:
        reference, table = reference_of(rel)[0], shipped(rel)
        for row in reference.rows:
            if row.outs.get("tie", "false").strip().lower() != "true":
                continue
            for inputs in row_inputs(reference, row):
                record = evaluate_table(table, inputs)
                if record["rule_id"] == row.rule_id:
                    break
            else:
                raise AssertionError(f"{rel}: no input reaches tie row {row.rule_id}")
            choice = MethodChoice(**record, choice_id=f"demo.select:{table.key}", inputs=inputs, decided_by="table")
            assert choice.tie and next_alternative(choice) is None, (rel, row.rule_id)
            seen += 1
    assert seen >= 7                       # test_selector's five, db_selection's and chart_choice's default rows


def test_run_goldens_compares_default_option_as_it_is_options_0_on_a_tie_else_none():
    def case(name: str, given: dict, want: object) -> dict:
        return {"name": name, "given": given, "expect": {"default_option": want}}

    table = shipped(SELECTOR)
    passing = {"table": "test_selector.csv", "cases": [case("tie", {}, "welch_t"),
                                                        case("bin2", arms("binary", 2, False, min_expected_count=10), None)]}
    assert run_goldens(table, passing) == ()
    failing = {"table": "test_selector.csv", "cases": [case("tie", {}, "mann_whitney_u"), case("tie_none", {}, None),
                                                        case("bin2", arms("binary", 2, False, min_expected_count=10), "x")]}
    assert run_goldens(table, failing) == (
        "tie: default_option = 'welch_t', expected 'mann_whitney_u' (rule default)",
        "tie_none: default_option = 'welch_t', expected None (rule default)",
        "bin2: default_option = None, expected 'x' (rule bin2)",
    )
