"""The turn protocol (docs/contracts/M3b.md section 6.3): `parse_action`, the unique-ids rule, the language-neutral schema, and
ADR-0014's wire mapping (`wire_name`, `tool_name`, `tool_defs`, `SUBMIT_TOOL`, the `{"tool_calls"}` input,
`NATIVE_PROTOCOL_TEXT`)."""
from __future__ import annotations

import hashlib
import json
import re

import pytest

from ds_agents.engine.protocol import (
    NATIVE_PROTOCOL_TEXT,
    PROTOCOL_TEXT,
    SUBMIT_TOOL,
    Act,
    ProtocolError,
    StepKindUnavailable,
    Submit,
    parse_action,
    tool_calls_schema,
    tool_defs,
    tool_name,
    turn_action_schema,
    wire_name,
)
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import TOOL_NAME, Budget, Step, ToolGrant
from ds_agents.services import profiler
from ds_agents.tools import builtin, sandbox_tools  # noqa: F401  (importing builtin registers the built-ins)
from ds_agents.tools import registry as tools
from tests.plan.golden import GOLDEN, ROOT, SCHEMAS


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


# --- ADR-0014: native tool carriage (M3b section 6.3, Revision 1) ------------------------------------------------------------

WIRE = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")                # the Messages API's tool name pattern (verified, ADR-0014 section 3)
PROTOCOL_TEXT_SHA256 = "89bd58cdc5db5bc1e3cdc7b6ee80d713b991b95fac91bae33f11c76f35ae5c6e"   # before ADR-0014: never changes
TOOL_DEFS_SHA256 = "9c3c0678576327f6f37b13eb8dfbba215106fb10621582ae05f64031ba528bd4"


def tc(*calls: tuple[str, object]) -> str:
    return json.dumps({"tool_calls": [{"name": n, "input": i} for n, i in calls]})


@pytest.fixture
def every_tool(monkeypatch):
    """The built-ins plus the two the orchestrator registers at start (sandbox.exec, profiler.profile), on a copy of the table."""
    table = dict(tools._IMPLS)
    monkeypatch.setattr(tools, "_IMPLS", table)
    for impl in (sandbox_tools.SANDBOX_EXEC, profiler.PROFILE):
        table.setdefault(impl.name, impl)
    return table


def test_wire_name_round_trips_every_registered_and_declared_tool(every_tool):
    names = set(every_tool) | {d.pattern for d in tools.DECLARED if "*" not in d.pattern}
    assert {"sandbox.exec", "artifact.write", "ask_owner", "profiler.profile"} <= names
    for name in names:
        assert re.fullmatch(TOOL_NAME, name) and "-" not in name
        wire = wire_name(name)
        assert WIRE.fullmatch(wire) and "." not in wire and tool_name(wire) == name
    assert wire_name("sandbox.exec") == "sandbox-exec" and wire_name("ask_owner") == "ask_owner"


def native_step(*grants: ToolGrant) -> Step:
    return Step(id="demo.work", title="Work", kind="agent_task", agent="analyst", tools=grants, side_effect_max="L2",
                budget=Budget(usd=1.0, tokens=1000, wall_s=60, tool_calls=4))


GOLDEN_GRANTS = (ToolGrant(name="sandbox.exec", level="L1"), ToolGrant(name="artifact.write", level="L1"),
                 ToolGrant(name="web.search", level="L2"), ToolGrant(name="ask_owner", level="L0"),
                 ToolGrant(name="artifact.read", level="L0"))


def test_tool_defs_follow_the_catalogue_order_skip_unimplemented_grants_and_end_with_submit(every_tool):
    defs = tool_defs(native_step(*GOLDEN_GRANTS))
    assert [d["name"] for d in defs] == ["artifact-read", "artifact-write", "ask_owner", "sandbox-exec", "submit"]
    assert defs[0] == {"name": "artifact-read", "description": "artifact.read (granted up to L0)",
                       "input_schema": tools.implementation("artifact.read").args_model.model_json_schema()}
    assert defs[-1] is not SUBMIT_TOOL and defs[-1] == SUBMIT_TOOL                     # a copy: nobody mutates the constant
    assert all(set(d) == {"name", "description", "input_schema"} for d in defs)        # no strict, nothing else
    assert all(WIRE.fullmatch(d["name"]) for d in defs)
    assert tool_defs(native_step(*reversed(GOLDEN_GRANTS))) == defs                     # pure: grant order does not matter


def test_tool_defs_golden_bytes(every_tool):
    """A schema drift (a pydantic upgrade, a catalogue edit) changes in-flight native bodies: caught here first (ADR-0014 8)."""
    assert hashlib.sha256(jcs(tool_defs(native_step(*GOLDEN_GRANTS)))).hexdigest() == TOOL_DEFS_SHA256


def test_the_submit_tool_is_the_submit_schema_without_its_type():
    schema = SUBMIT_TOOL["input_schema"]
    full = Submit.model_json_schema()
    assert "type" in full["properties"] and "type" not in schema["properties"]
    assert "type" not in schema.get("required", [])
    assert set(schema["properties"]) == set(full["properties"]) - {"type"} and schema["$defs"] == full["$defs"]
    assert SUBMIT_TOOL["name"] == "submit" and "artifact.write" in SUBMIT_TOOL["description"]


def test_a_grant_named_submit_cannot_be_carried_natively():
    with pytest.raises(StepKindUnavailable, match="submit"):
        tool_defs(native_step(ToolGrant(name="submit", level="L0")))


def test_native_tool_calls_become_an_act_with_positional_ids_and_dotted_names():
    action = parse_action(tc(("sandbox-exec", {"code": "print(1)"}), ("artifact-read", {"ref": "x"}), ("ask_owner", {})))
    assert isinstance(action, Act)
    assert [(c.id, c.tool) for c in action.calls] == [("c1", "sandbox.exec"), ("c2", "artifact.read"), ("c3", "ask_owner")]
    assert action.calls[0].args == {"code": "print(1)"}


def test_a_lone_native_submit_becomes_a_submit():
    ref = "art://demo/sha256/" + "b" * 64
    action = parse_action(tc(("submit", {"outputs": [{"name": "result", "ref": ref}], "assumptions": ["iid"]})))
    assert isinstance(action, Submit) and action.outputs[0].ref == ref and action.assumptions == ("iid",)
    assert isinstance(parse_action(tc(("submit", {}))), Submit)


def test_an_unknown_native_name_still_parses_so_that_check_call_journals_its_refusal():
    action = parse_action(tc(("ghost-tool", {})))
    assert isinstance(action, Act) and action.calls[0].tool == "ghost.tool"


@pytest.mark.parametrize("text", [
    tc(),                                                                              # empty
    tc(*[("artifact-read", {})] * 5),                                                  # more than four
    tc(("submit", {}), ("artifact-read", {})),                                         # submit mixed with other calls
    tc(("artifact-read", {}), ("submit", {})),
    tc(("submit", {}), ("submit", {})),
    tc(("artifact-read", [])),                                                         # input not an object
    tc(("artifact-read", "x")),
    tc(("artifact-read", None)),
    json.dumps({"tool_calls": "x"}),
    json.dumps({"tool_calls": [{"name": "artifact-read"}]}),
    json.dumps({"tool_calls": [{"input": {}}]}),
    json.dumps({"tool_calls": [{"name": 3, "input": {}}]}),
    json.dumps({"tool_calls": [{"name": "artifact-read", "input": {}}], "type": "act"}),   # one shape at a time
    tc(("submit", {"claims": [{"id": "n1", "text": "t", "kind": "number"}]})),        # Submit's own rules still hold
])
def test_every_malformed_tool_calls_shape_is_a_protocol_error(text):
    with pytest.raises(ProtocolError):
        parse_action(text)


def test_the_tool_calls_schema_file_is_the_generated_one_and_the_golden_parses():
    expected = (json.dumps(tool_calls_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    assert (SCHEMAS / "tool_calls.v1.json").read_bytes().replace(b"\r\n", b"\n") == expected
    golden = json.loads((GOLDEN / "tool_calls.v1.json").read_text(encoding="utf-8"))
    action = parse_action(json.dumps(golden))
    assert isinstance(action, Act) and action.calls[0].tool == "sandbox.exec" and "os.walk" in action.calls[0].args["code"]


def test_the_native_protocol_text_is_the_frozen_block_of_the_contract_and_the_json_text_is_unchanged():
    m3b = (ROOT / "docs" / "contracts" / "M3b.md").read_text(encoding="utf-8")
    block = m3b.split("`NATIVE_PROTOCOL_TEXT` (`protocol.py`, a constant; frozen):\n\n```text\n", 1)[1].split("```", 1)[0]
    assert NATIVE_PROTOCOL_TEXT == block and NATIVE_PROTOCOL_TEXT != PROTOCOL_TEXT
    assert hashlib.sha256(PROTOCOL_TEXT.encode()).hexdigest() == PROTOCOL_TEXT_SHA256        # not one byte changed
