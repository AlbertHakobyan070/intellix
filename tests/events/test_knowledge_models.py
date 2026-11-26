"""The data models of M6's knowledge kinds and M8's `eta.updated` (docs/contracts/M6.md §9.1; M8.md §2.10 and §21.1 item 4).

Hermetic. Part 1: each model's JSON Schema (`contracts/schemas/event_<kind>.v1.json`) and a golden instance
(`contracts/golden/event_<kind>.v1.json`), serialised as M1.md §2.7 has it; `DSA_WRITE_SCHEMAS=1` rewrites both. Part 2: the
validators refuse what the contract excludes. Part 3: an `eta.updated` event validates against `EtaUpdated` and folds on the
progress card (gateway/cards.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.eta.models import EtaUpdated
from ds_agents.events.models import (
    EVENT_MODELS,
    KnowledgeArgusProgress,
    KnowledgeConflict,
    KnowledgeEvidenceAdded,
    KnowledgeRouteDecided,
)
from ds_agents.gateway.cards import CardEvent, CardState, fold
from ds_agents.knowledge.router import RouteDecision

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
SHA = "b" * 64
BUNDLE = "eb_" + "0123456789abcdef0123456789"
RUN = "run_01JC000000000000000000000A"

ROUTE_DECIDED = {"sub_question": "q1", "kind": "method", "route": "noetrix", "reason": "the vault covers methods",
                 "classified_by": "declared", "attempt_index": 0, "bundle_id": BUNDLE}
EVIDENCE_ADDED = {"bundle_id": BUNDLE, "bundle_sha256": SHA, "sub_question": "q1", "route": "noetrix", "coverage": "partial",
                  "confidence": "medium", "items": 3, "citable": 2, "warnings": ["coverage_unjudged", "quote_unverified"],
                  "dropped": {"source_url_refused": 1}}
CONFLICT = {"bundle_id": BUNDLE, "bundle_sha256": SHA, "conflict_id": "c1", "rule": "method", "status": "resolved",
            "items": ["nx001", "wb001"], "winner": "nx001", "note": "owner"}
ARGUS_PROGRESS = {"argus_run_id": "r_0123456789", "stage": "researching", "status": "running", "seq": 4, "eta_s": 600.0,
                  "exa_usd": None}
ETA_UPDATED = {"revision": 1, "p50_s": 200.0, "p80_s": 420.0, "basis": "history", "n": 7, "owner_wait": False,
               "method": "monte_carlo", "step": {"step_id": "analyst.test", "p50_s": 120.0, "p80_s": 290.0}, "queue_s": 0.0,
               "seed": 123456789, "draws": 1000}

GOLDEN_INSTANCES = {
    "knowledge.route_decided": (KnowledgeRouteDecided, ROUTE_DECIDED),
    "knowledge.evidence_added": (KnowledgeEvidenceAdded, EVIDENCE_ADDED),
    "knowledge.conflict": (KnowledgeConflict, CONFLICT),
    "knowledge.argus_progress": (KnowledgeArgusProgress, ARGUS_PROGRESS),
    "eta.updated": (EtaUpdated, ETA_UPDATED),
}


def stem(kind: str) -> str:
    return f"event_{kind.replace('.', '_')}.v1.json"


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected          # git on Windows may check out CRLF


# --- 1. the map, the schemas and the goldens --------------------------------------------------------------------------------


def test_each_kind_maps_to_its_model():
    for kind, (model, _) in GOLDEN_INSTANCES.items():
        assert EVENT_MODELS[kind] is model, kind
    assert issubclass(KnowledgeRouteDecided, RouteDecision)
    assert set(KnowledgeRouteDecided.model_fields) == set(RouteDecision.model_fields) | {"bundle_id"}


@pytest.mark.parametrize("kind", GOLDEN_INSTANCES)
def test_the_schema_file_is_the_generated_one(kind):
    check_file(SCHEMAS / stem(kind), serialise(GOLDEN_INSTANCES[kind][0].model_json_schema()))


@pytest.mark.parametrize("kind", GOLDEN_INSTANCES)
def test_the_golden_instance_validates_and_regenerates_byte_equal(kind):
    model, instance = GOLDEN_INSTANCES[kind]
    built = model.model_validate(instance)
    check_file(GOLDEN / stem(kind), serialise(built.model_dump(mode="json")))
    again = model.model_validate_json((GOLDEN / stem(kind)).read_bytes())
    assert again == built and again.model_dump(mode="json") == instance


def test_the_eta_updated_schema_is_the_eta_packages_one():
    assert (SCHEMAS / "event_eta_updated.v1.json").read_bytes() == (SCHEMAS / "eta_eta_updated.v1.json").read_bytes()


# --- 2. validators ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("kind", "change"), [
    ("knowledge.route_decided", {"bundle_id": "eb_short"}),
    ("knowledge.route_decided", {"route": "google"}),
    ("knowledge.route_decided", {"attempt_index": -1}),
    ("knowledge.evidence_added", {"bundle_sha256": "abc"}),
    ("knowledge.evidence_added", {"citable": 4}),                       # more citable than items
    ("knowledge.evidence_added", {"items": -1}),
    ("knowledge.evidence_added", {"warnings": ["quote_unverified", "coverage_unjudged"]}),   # not sorted
    ("knowledge.evidence_added", {"warnings": ["quote_unverified", "quote_unverified"]}),    # not unique
    ("knowledge.evidence_added", {"warnings": ["no_such_code"]}),
    ("knowledge.evidence_added", {"dropped": {"source_url_refused": -1}}),
    ("knowledge.evidence_added", {"dropped": {"Bad Code": 1}}),
    ("knowledge.evidence_added", {"coverage": "full"}),
    ("knowledge.evidence_added", {"confidence": "certain"}),
    ("knowledge.evidence_added", {"sub_question": "Which test fits?"}),  # the id, never the text
    ("knowledge.conflict", {"rule": "taste"}),
    ("knowledge.conflict", {"status": "closed"}),
    ("knowledge.conflict", {"items": ["nx001"]}),
    ("knowledge.conflict", {"items": ["nx001", "nx001"]}),
    ("knowledge.conflict", {"items": ["nx001", "not an id"], "winner": "nx001"}),
    ("knowledge.conflict", {"winner": "ar001"}),                         # not one of items
    ("knowledge.conflict", {"winner": None}),                            # resolved without a winner
    ("knowledge.conflict", {"note": "n" * 201}),
    ("knowledge.argus_progress", {"stage": ""}),
    ("knowledge.argus_progress", {"stage": "s" * 65}),
    ("knowledge.argus_progress", {"argus_run_id": "r" * 65}),
    ("knowledge.argus_progress", {"seq": -1}),
    ("knowledge.argus_progress", {"eta_s": -1.0}),
    ("knowledge.argus_progress", {"exa_usd": float("nan")}),
    ("eta.updated", {"p80_s": 100.0}),                                   # p80 below p50 (M8 §18 item 3)
])
def test_a_value_outside_the_contract_is_refused(kind, change):
    with pytest.raises(ValidationError):
        EVENT_MODELS[kind].model_validate({**GOLDEN_INSTANCES[kind][1], **change})


@pytest.mark.parametrize(("kind", "change"), [
    ("knowledge.conflict", {"status": "open", "winner": None, "note": ""}),
    ("knowledge.conflict", {"rule": "data", "status": "open", "winner": None}),
    ("knowledge.evidence_added", {"items": 0, "citable": 0, "warnings": [], "dropped": {}, "coverage": "gap"}),
    ("knowledge.evidence_added", {"warnings": ["route_needs_step:argus"]}),
    ("knowledge.argus_progress", {"argus_run_id": None, "stage": "queued", "status": None, "seq": None, "eta_s": None}),
    ("knowledge.argus_progress", {"stage": "events_reset"}),
    ("knowledge.route_decided", {"classified_by": "rules_routing", "attempt_index": 2, "route": "model"}),
])
def test_values_the_emitters_can_produce_are_accepted(kind, change):
    EVENT_MODELS[kind].model_validate({**GOLDEN_INSTANCES[kind][1], **change})


def test_the_queued_and_relay_shapes_need_only_their_stage():
    assert KnowledgeArgusProgress.model_validate({"stage": "queued", "eta_s": 30.0}).argus_run_id is None
    assert KnowledgeArgusProgress.model_validate({"stage": "relay"}).eta_s is None


# --- 3. eta.updated on the progress card ------------------------------------------------------------------------------------


def test_an_eta_updated_event_validates_and_folds_on_the_progress_card():
    data = EVENT_MODELS["eta.updated"].model_validate(ETA_UPDATED).model_dump(mode="json")
    state = fold(CardState.empty(RUN), CardEvent(seq=9, kind="eta.updated", data=data))
    assert state.eta == (200.0, 420.0, "history", 7) and state.seq == 9
