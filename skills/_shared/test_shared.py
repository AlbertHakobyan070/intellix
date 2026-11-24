"""Tests of the reference decision-table evaluator and the condition parser."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _shared.condition import ParseError, evaluate, parse, paths, validate_roots  # noqa: E402
from _shared.decision_table import DecisionTable, TableError, parse_cell, run_goldens  # noqa: E402

TABLE = """rule_id,profile.kind,profile.n,out.method,out.tie,out.options,why_not,source
small_a,a,<30,m_small_a,false,*,"b: not a",S1
any_a,a,*,m_a,false,*,"small handled above",S2
big,"{a,b}","[30,inf]",m_big,false,*,"c: unknown",S3
default,*,*,tie,true,"{m_a,m_big}","nothing matched",-
"""


# --- cells ------------------------------------------------------------------------------------

@pytest.mark.parametrize("cell,present,value,expected", [
    ("*", False, None, True),
    ("*", True, "x", True),
    ("a", True, "a", True),
    ("a", True, "b", False),
    ("a", False, None, False),
    ("12", True, 12, True),
    ("12", True, 12.0000000001, True),
    ("true", True, True, True),
    ("true", True, 1, False),               # bools are not numbers
    ("null", True, None, True),
    ("{a,b}", True, "b", True),
    ("!{a,b}", True, "c", True),
    ("!{a,b}", True, "a", False),
    ("[0,30)", True, 29.9, True),
    ("[0,30)", True, 30, False),
    ("(2,inf]", True, 3, True),
    ("(2,inf]", True, 2, False),
    ("(2,inf]", True, "3", False),          # strings never match ranges
    ("<5", True, 4.9, True),
    ("<5", True, 5, False),
    (">=5", True, 5, True),
    ("!=5", True, 6, True),
    ("!=a", True, "b", True),
])
def test_parse_cell_and_match(cell, present, value, expected):
    assert parse_cell(cell).matches(present, value) is expected


@pytest.mark.parametrize("bad", ["", "{}", "[5,1]", "a b", "{a,", "<>3"])
def test_bad_cells_raise(bad):
    with pytest.raises(TableError):
        parse_cell(bad)


# --- tables -----------------------------------------------------------------------------------

def test_first_match_and_alternatives():
    t = DecisionTable.from_text(TABLE)
    assert t.validate() == []
    r = t.evaluate({"profile": {"kind": "a", "n": 10}})
    assert r["rule_id"] == "small_a"
    assert r["selected"]["method"] == "m_small_a"
    assert [a["rule_id"] for a in r["alternatives"]] == ["any_a", "default"]
    assert r["rule_or_rationale"].startswith("table:table.csv@") and r["rule_or_rationale"].endswith("#small_a")
    assert r["why_not"] == "b: not a" and r["source"] == "S1"
    assert r["tie"] is False and r["options"] == []


def test_missing_input_matches_only_wildcards():
    t = DecisionTable.from_text(TABLE)
    r = t.evaluate({"profile": {"kind": "a"}})
    assert r["rule_id"] == "any_a"
    assert r["missing_inputs"] == ["profile.n"]


def test_default_row_is_a_tie():
    t = DecisionTable.from_text(TABLE)
    r = t.evaluate({"profile": {"kind": "zzz", "n": 1}})
    assert r["rule_id"] == "default" and r["tie"] is True
    assert sorted(r["options"]) == ["m_a", "m_big"]


@pytest.mark.parametrize("mutation,fragment", [
    (lambda s: s.replace("default,*,*,tie,true,\"{m_a,m_big}\",\"nothing matched\",-\n", ""), "last row must be rule_id=default"),
    (lambda s: s.replace("default,*,*,tie", "default,a,*,tie"), "default row must be all wildcards"),
    (lambda s: s.replace("any_a,a,*", "any_a,*,*"), "all wildcards but not the default"),
    (lambda s: s.replace("big,\"{a,b}\"", "small_a,\"{a,b}\""), "duplicate rule_id"),
    (lambda s: s.replace("S2", ""), "source is empty"),
    (lambda s: s.replace("rule_id,profile.kind", "rule_id,kind"), "not a dotted input path"),
    (lambda s: s.replace("m_small_a,false,*,\"b: not a\",S1", "m_small_a,false,\"b: not a\",S1"), "cells, header has"),
    (lambda s: s.replace("\"{m_a,m_big}\"", "*"), "tie row needs out.options"),
])
def test_validation_errors(mutation, fragment):
    t = DecisionTable.from_text(mutation(TABLE))
    assert any(fragment in e for e in t.validate()), t.validate()
    with pytest.raises(TableError):
        t.evaluate({})


def test_goldens_runner(tmp_path: Path):
    table = tmp_path / "t.csv"
    table.write_text(TABLE, encoding="utf-8")
    golden = tmp_path / "t.golden.json"
    golden.write_text(json.dumps({"table": "t.csv", "cases": [
        {"name": "small", "given": {"profile": {"kind": "a", "n": 3}},
         "expect": {"rule_id": "small_a", "out.method": "m_small_a"}},
        {"name": "tie", "given": {"profile": {"kind": "q", "n": 3}},
         "expect": {"rule_id": "default", "tie": True, "options": ["m_big", "m_a"]}},
        {"name": "wrong on purpose", "given": {"profile": {"kind": "b", "n": 40}}, "expect": {"rule_id": "small_a"}},
    ]}), encoding="utf-8")
    failures = run_goldens(table, golden)
    assert len(failures) == 1 and failures[0].startswith("wrong on purpose")


def test_digest_is_stable_and_in_rationale():
    a = DecisionTable.from_text(TABLE)
    b = DecisionTable.from_text(TABLE)
    assert a.digest == b.digest
    assert a.digest[:12] in a.evaluate({"profile": {"kind": "a", "n": 1}})["rule_or_rationale"]


# --- conditions -------------------------------------------------------------------------------

def test_condition_ast_and_evaluation():
    text = "profile.n_rows >= 30 and (design.paired == true or profile.outcome.type in {'binary', 'count'})"
    ast = parse(text)
    assert ast["op"] == "and" and ast["args"][1]["op"] == "or"
    assert paths(ast) == ["profile.n_rows", "design.paired", "profile.outcome.type"]
    assert validate_roots(ast) == []
    assert evaluate(ast, {"profile": {"n_rows": 50, "outcome": {"type": "count"}}, "design": {"paired": False}})
    assert not evaluate(ast, {"profile": {"n_rows": 10, "outcome": {"type": "count"}}, "design": {"paired": True}})
    assert not evaluate(ast, {"profile": {"n_rows": 50}})          # missing paths are false
    json.dumps(ast)                                                  # JSON-serialisable


def test_condition_ranges_null_exists_not():
    assert evaluate(parse("profile.n in [0, 30)"), {"profile": {"n": 29.5}})
    assert not evaluate(parse("profile.n in [0, 30)"), {"profile": {"n": 30}})
    assert evaluate(parse("profile.n not in (2, inf]"), {"profile": {"n": 2}})
    assert evaluate(parse("profile.target is null"), {"profile": {}})
    assert evaluate(parse("profile.target is null"), {"profile": {"target": None}})
    assert evaluate(parse("profile.target is not null"), {"profile": {"target": "y"}})
    assert evaluate(parse("profile.target exists"), {"profile": {"target": None}})
    assert not evaluate(parse("profile.target exists"), {"profile": {}})
    assert evaluate(parse("not profile.flag == true"), {"profile": {"flag": False}})
    assert evaluate(parse('params.mode == "analyze"'), {"params": {"mode": "analyze"}})
    assert not evaluate(parse("profile.n > 3"), {"profile": {"n": True}})   # bools are not numbers


@pytest.mark.parametrize("bad", [
    "", "profile.n", "profile.n >=", "profile.n in [1,2", "__import__('os')", "profile.n == (1)",
    "profile.n ** 2 > 1", "profile.n > 3 and", "and profile.n > 3", "profile.n in {}",
])
def test_condition_parse_errors(bad):
    with pytest.raises(ParseError):
        parse(bad)


def test_unknown_root_is_reported():
    assert validate_roots(parse("os.environ == 'x'")) == ["os.environ"]


def test_goldens_runner_default_option_is_the_first_option_on_a_tie_else_null(tmp_path: Path):
    table = tmp_path / "t.csv"
    table.write_text(TABLE, encoding="utf-8")
    tie, non_tie = {"profile": {"kind": "q", "n": 3}}, {"profile": {"kind": "a", "n": 3}}

    def run(given, default_option):
        golden = tmp_path / "t.golden.json"
        golden.write_text(json.dumps({"table": "t.csv", "cases": [
            {"name": "c", "given": given, "expect": {"default_option": default_option}}]}), encoding="utf-8")
        return run_goldens(table, golden)

    assert run(tie, "m_a") == [] and len(run(tie, "m_big")) == 1      # the first option, compared unsorted
    assert run(non_tie, None) == [] and len(run(non_tie, "m_a")) == 1
