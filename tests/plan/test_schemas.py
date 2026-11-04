"""The language-neutral JSON Schemas of the Plan IR (docs/contracts/M1.md 2.7, ADR-0007).

Each file of contracts/schemas/ is the model's own schema serialised with json.dumps(indent=2, sort_keys=True,
ensure_ascii=True) + "\\n". This test regenerates them and compares bytes; DSA_WRITE_SCHEMAS=1 rewrites the files instead."""
from __future__ import annotations

import json
import os

import pytest
from pydantic import TypeAdapter

from ds_agents.plan.ir import (
    Capacity,
    Claim,
    Cond,
    Conflict,
    Credibility,
    GateDecision,
    GateState,
    OutputClaim,
    PlanRevision,
)

from .golden import SCHEMAS

GENERATORS = {
    "plan_revision": lambda: PlanRevision.model_json_schema(),
    "cond": lambda: TypeAdapter(Cond).json_schema(),
    "capacity": lambda: Capacity.model_json_schema(),
    "gate_decision": lambda: GateDecision.model_json_schema(),
    "gate_state": lambda: GateState.model_json_schema(),
    "claim": lambda: Claim.model_json_schema(),
    "output_claim": lambda: OutputClaim.model_json_schema(),
    "credibility": lambda: Credibility.model_json_schema(),
    "conflict": lambda: Conflict.model_json_schema(),
}


def serialise(schema: dict) -> bytes:
    return (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


@pytest.mark.parametrize("name", GENERATORS)
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"{name}.v1.json"
    expected = serialise(GENERATORS[name]())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def test_no_other_schema_file_is_owned_by_the_plan_ir():
    owned = {f"{name}.v1.json" for name in GENERATORS}
    assert owned <= {p.name for p in SCHEMAS.glob("*.json")}


def test_the_plan_schema_includes_every_nested_model():
    schema = PlanRevision.model_json_schema()
    names = set(schema["$defs"])
    for model in ("Step", "Budget", "Pins", "RunInput", "GatePolicy", "Preregistration", "Hypothesis", "MethodChoice",
                  "RetryPolicy", "GateSpec", "ToolGrant", "OwnerAsk", "EtaPrior", "Origin", "ArtifactContract", "InputBinding",
                  "CheckSpec", "CriticSpec", "CondBool", "CondNot", "CondCmp", "CondIn", "CondRange", "CondPath", "CondConst"):
        assert model in names, model
    assert schema["additionalProperties"] is False and "run_id" in schema["required"]
    assert schema["properties"]["schema_v"]["const"] == 1


def test_the_cond_schema_is_a_discriminated_union_on_op():
    schema = TypeAdapter(Cond).json_schema()
    assert schema["discriminator"]["propertyName"] == "op"
    mapping = schema["discriminator"]["mapping"]
    assert set(mapping) == {"and", "or", "not", "==", "!=", "<", "<=", ">", ">=", "in", "not_in", "in_range", "not_in_range",
                            "exists", "is_null", "is_not_null", "const"}
    assert len(schema["oneOf"]) == 7


def test_the_schemas_hold_no_non_ascii_text_and_end_with_one_newline():
    for name in GENERATORS:
        data = serialise(GENERATORS[name]())
        assert data.endswith(b"}\n") and not data.endswith(b"\n\n") and b"\r" not in data
        json.loads(data)
