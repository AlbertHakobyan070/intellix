"""The turn protocol (docs/contracts/M3b.md section 6.3): `parse_action`, the unique-ids rule, the language-neutral schema."""
from __future__ import annotations

import json

import pytest

from ds_agents.engine.protocol import PROTOCOL_TEXT, Act, ProtocolError, Submit, parse_action, turn_action_schema
from tests.plan.golden import SCHEMAS


def call(i: int = 1, tool: str = "artifact.read", **args) -> dict:
    return {"id": f"c{i}", "tool": tool, "args": args}


def test_an_act_parses_with_its_calls_in_order():
    action = parse_action(json.dumps({"type": "act", "calls": [call(1, ref="art://demo/sha256/" + "a" * 64), call(2)]}))
    assert isinstance(action, Act) and [c.id for c in action.calls] == ["c1", "c2"]
    assert action.calls[0].args["ref"].startswith("art://demo")


def test_a_submit_parses_with_its_outputs_claims_and_notes():
    ref = "art://demo/sha256/" + "b" * 64
    action = parse_action(json.dumps({
        "type": "submit", "outputs": [{"name": "result", "ref": ref}],
        "claims": [{"id": "n1", "text": "mean", "kind": "number", "value": 2.5, "sources": [ref]}],
        "assumptions": ["iid"], "open_questions": ["why"]}))
    assert isinstance(action, Submit) and action.outputs[0].ref == ref and action.claims[0].value == 2.5
    assert action.assumptions == ("iid",) and action.open_questions == ("why",)


@pytest.mark.parametrize("text", [
    "not json",
    "[]",
    "{}",
    json.dumps({"type": "think"}),
    json.dumps({"type": "act", "calls": []}),
    json.dumps({"type": "act", "calls": [call(i) for i in range(1, 6)]}),               # at most four
    json.dumps({"type": "act", "calls": [call(1), call(1)]}),                           # ids unique
    json.dumps({"type": "act", "calls": [{"id": "BAD ID", "tool": "x"}]}),
    json.dumps({"type": "act", "calls": [{"id": "c1", "tool": ""}]}),
    json.dumps({"type": "act", "calls": [call(1)], "extra": 1}),
    json.dumps({"type": "submit", "claims": [{"id": "n1", "text": "t", "kind": "number"}]}),   # a number states a value
])
def test_anything_else_is_a_protocol_error(text):
    with pytest.raises(ProtocolError):
        parse_action(text)


def test_a_tool_name_that_is_not_a_tool_name_still_parses_so_that_it_is_a_journaled_refusal_later():
    action = parse_action(json.dumps({"type": "act", "calls": [{"id": "c1", "tool": "Not A Tool!"}]}))
    assert action.calls[0].tool == "Not A Tool!"


def test_the_schema_file_is_the_generated_one():
    expected = (json.dumps(turn_action_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    path = SCHEMAS / "turn_action.v1.json"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected
    assert turn_action_schema()["discriminator"]["propertyName"] == "type"


def test_the_protocol_text_is_a_constant_with_nothing_that_varies():
    assert "act" in PROTOCOL_TEXT and "submit" in PROTOCOL_TEXT
    assert PROTOCOL_TEXT == PROTOCOL_TEXT.strip() + "\n"
