"""The producer carrier and the relayed ARGUS plan gate (docs/contracts/M6.md §3.6, §7.5; §13 W0k-b; Erratum 3 §19.3, W0k-b2a).

Hermetic. `producer` is additive with a null default on `OutputEntry` (events/models.py) and `OutputRef` (engine/state.py): a
null one is never serialised, so an event or snapshot recorded before the change validates, folds and re-serialises to the same
bytes, and so does every output embedded in a golden under `contracts/golden/`. `plan_program._refs` copies the entry's value.
`ArgusPlanBody` is a member of `gates.Body`, so it validates as a `GatePayload` body."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.engine.gates import ArgusPlanBody, GatePayload, payload_sha256
from ds_agents.engine.plan_program import _refs
from ds_agents.engine.state import Attempt, OutputRef, Producer
from ds_agents.events.models import EVENT_MODELS, OutputEntry, StepEnded
from ds_agents.gateway.cards import CardEvent, CardState, fold

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "contracts" / "golden"
SHA = "a" * 64
RUN = "run_01JC000000000000000000000A"
ALIAS = "art://demo/" + RUN + "/research.knowledge/evidence_q1"
PRODUCERS = ("evidence.write", "argus.research", "knowledge.program")


# --- the carrier ------------------------------------------------------------------------------------------------------------


def test_producer_is_the_three_names_of_the_contract():
    from typing import get_args
    assert get_args(Producer) == PRODUCERS


@pytest.mark.parametrize("producer", PRODUCERS)
def test_an_entry_and_a_ref_carry_a_producer_and_serialise_it(producer):
    entry = OutputEntry(name="evidence_q1", alias=ALIAS, sha256=SHA, producer=producer)
    ref = OutputRef(name="evidence_q1", sha256=SHA, producer=producer)
    assert entry.model_dump(mode="json")["producer"] == producer == ref.model_dump(mode="json")["producer"]
    assert OutputEntry.model_validate_json(entry.model_dump_json()) == entry
    assert OutputRef.model_validate_json(ref.model_dump_json()) == ref


@pytest.mark.parametrize("model", [OutputEntry, OutputRef])
def test_another_producer_is_refused(model):
    data = {"name": "evidence_q1", "alias": ALIAS, "sha256": SHA} if model is OutputEntry else {"name": "x", "sha256": SHA}
    with pytest.raises(ValidationError, match="producer"):
        model.model_validate({**data, "producer": "artifact.write"})


def test_a_null_producer_is_not_serialised():
    entry = OutputEntry(name="answer", alias=ALIAS, sha256=SHA)
    ref = OutputRef(name="answer", sha256=SHA)
    assert entry.producer is None and ref.producer is None
    assert entry.model_dump(mode="json") == {"name": "answer", "alias": ALIAS, "sha256": SHA}
    assert ref.model_dump(mode="json") == {"name": "answer", "sha256": SHA}
    assert b"producer" not in entry.model_dump_json().encode() + ref.model_dump_json().encode()
    explicit = OutputEntry(name="answer", alias=ALIAS, sha256=SHA, producer=None)
    assert explicit.model_dump(mode="json") == entry.model_dump(mode="json")


def test_an_event_recorded_before_the_change_validates_folds_and_re_serialises_byte_equal():
    old = {"revision": 1, "attempt": 1, "resource": "interactive", "duration_ms": 1200,
           "outputs": [{"name": "answer", "alias": ALIAS, "sha256": SHA}], "error": None}
    model = EVENT_MODELS["step.completed"]
    assert model is StepEnded
    event = model.model_validate(old)
    assert event.outputs[0].producer is None and event.model_dump(mode="json") == old
    folded = fold(CardState.empty(RUN), CardEvent(seq=5, kind="step.completed", step_id="research.knowledge", attempt=1,
                                                  data=old))
    assert dict(folded.steps)["research.knowledge"].state == "succeeded" and folded.seq == 5


def test_a_payload_digest_is_unchanged_by_a_null_producer():
    from ds_agents.engine.gates import ReviewBody
    payload = GatePayload(kind="review", title="Review", prompt="ok?", run_id=RUN, revision=1, step_id="research.knowledge",
                          body=ReviewBody(outputs=(OutputEntry(name="answer", alias=ALIAS, sha256=SHA),)))
    stored = payload.model_dump(mode="json")
    assert "producer" not in stored["body"]["outputs"][0]
    assert payload_sha256(GatePayload.model_validate(stored)) == payload_sha256(payload)


# --- _refs ------------------------------------------------------------------------------------------------------------------


def test_refs_copies_the_producer_and_leaves_an_old_row_null():
    rows = [{"name": "evidence_q2", "alias": ALIAS, "sha256": "b" * 64, "producer": "evidence.write"},
            {"name": "answer", "alias": ALIAS, "sha256": SHA},
            {"name": "evidence_q1", "alias": ALIAS, "sha256": SHA, "producer": "knowledge.program"}]
    refs = _refs(rows)
    assert [(r.name, r.producer) for r in refs] == [("answer", None), ("evidence_q1", "knowledge.program"),
                                                    ("evidence_q2", "evidence.write")]
    attempt = Attempt(revision=1, attempt=1, status="succeeded", step_key=SHA, resource="batch", outputs=refs)
    dumped = attempt.model_dump(mode="json")["outputs"]
    assert dumped[0] == {"name": "answer", "sha256": SHA} and dumped[1]["producer"] == "knowledge.program"
    assert Attempt.model_validate(attempt.model_dump(mode="json")) == attempt


def test_refs_refuses_a_row_with_an_unknown_producer():
    with pytest.raises(ValidationError):
        _refs([{"name": "x", "alias": ALIAS, "sha256": SHA, "producer": "cell"}])


# --- the goldens ------------------------------------------------------------------------------------------------------------


def _outputs(value, found: list) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key == "outputs" and isinstance(inner, list):
                found.extend(o for o in inner if isinstance(o, dict))
            _outputs(inner, found)
    elif isinstance(value, list):
        for inner in value:
            _outputs(inner, found)


def test_every_golden_output_entry_and_ref_re_serialises_byte_equal():
    checked = 0
    for path in sorted(GOLDEN.glob("*.json")):
        found: list[dict] = []
        _outputs(json.loads(path.read_text(encoding="utf-8")), found)
        for output in found:
            assert "producer" not in output, path.name
            model = {frozenset({"name", "alias", "sha256"}): OutputEntry, frozenset({"name", "sha256"}): OutputRef}.get(
                frozenset(output))
            if model is None:
                continue
            assert model.model_validate(output).model_dump(mode="json") == output, path.name
            checked += 1
    assert checked >= 10                    # schedule, schedule_m5, cards and gate goldens embed both shapes


# --- ArgusPlanBody (§7.5) ---------------------------------------------------------------------------------------------------


def argus_body(**over) -> dict:
    body = {"kind": "argus_plan", "argus_run_id": "r_0123456789", "topic": "Current pandas release notes",
            "sub_questions": ["What changed in 2.3?", "Which deprecations matter?"],
            "sources": [{"title": "pandas docs", "url": "https://pandas.pydata.org/docs/whatsnew/"}],
            "knobs": {"length": "short", "depth": "standard", "recency": "year"}}
    return {**body, **over}


def argus_payload(**over) -> dict:
    return {"kind": "argus_plan", "title": "ARGUS research plan", "prompt": "Approve the research plan?", "run_id": RUN,
            "revision": 1, "step_id": "research.knowledge", "body": argus_body(**over)}


def test_argus_plan_body_validates_as_a_gate_payload_body():
    payload = GatePayload.model_validate(argus_payload())
    assert isinstance(payload.body, ArgusPlanBody) and payload.body.kind == "argus_plan"
    assert GatePayload.model_validate_json(payload.model_dump_json()) == payload
    assert payload_sha256(payload) == payload_sha256(GatePayload.model_validate(payload.model_dump(mode="json")))


def test_an_argus_body_under_another_gate_kind_is_refused():
    with pytest.raises(ValidationError, match="argus_plan"):
        GatePayload.model_validate({**argus_payload(), "kind": "plan"})


@pytest.mark.parametrize("over", [
    {"argus_run_id": "r" * 65},
    {"topic": "t" * 301},
    {"sub_questions": [f"q{i}?" for i in range(13)]},
    {"sub_questions": ["s" * 301]},
    {"sources": [{"title": "x", "url": f"https://example.org/{i}"} for i in range(21)]},
    {"sources": [{"title": "x", "url": "javascript:alert(1)"}]},
    {"sources": [{"title": "x" * 301, "url": "https://example.org/"}]},
    {"sources": [{"title": "x", "url": "https://example.org/", "extra": 1}]},
    {"surprise": 1},
])
def test_an_argus_body_outside_the_contract_is_refused(over):
    with pytest.raises(ValidationError):
        GatePayload.model_validate(argus_payload(**over))


def test_the_bounds_are_inclusive():
    body = ArgusPlanBody.model_validate(argus_body(
        sub_questions=[f"q{i}?" for i in range(12)],
        sources=[{"title": "x", "url": f"https://example.org/{i}"} for i in range(20)], argus_run_id="r" * 64))
    assert len(body.sub_questions) == 12 and len(body.sources) == 20


def test_the_gate_payload_schema_names_the_argus_plan_body():
    schema = GatePayload.model_json_schema()
    assert "argus_plan" in schema["properties"]["body"]["discriminator"]["mapping"]
