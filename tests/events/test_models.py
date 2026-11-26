"""The data models of the kinds M1 emits (docs/contracts/M1.md §8.3, `extra="forbid"`) and their language-neutral JSON
Schemas (§3.4).

Each file `contracts/schemas/event_<kind with "." as "_">.v1.json` is the model's own schema serialised as in §2.7:
`json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\\n"`. `EventRow` (§8.4, the frozen model of the
`core.events` columns that `follow` and the JSONL mirror expose) has `event_row.v1.json` by the same rule. This test
regenerates them and compares bytes; `DSA_WRITE_SCHEMAS=1` rewrites the files instead."""
import dataclasses
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.events.kinds import load_event_kinds
from ds_agents.events.listen import EventRow
from ds_agents.events.models import (
    EVENT_MODELS,
    ArtifactRegistered,
    BudgetReserved,
    BudgetWarning80,
    CallReissuedUncommitted,
    LlmCall,
    RunFenced,
    StepStarted,
)
from ds_agents.llm import CallRecord
from tests.events.support import record, sha

SCHEMAS = Path(__file__).resolve().parents[2] / "contracts" / "schemas"
KEY = sha("call")
GATE = "gate_01JC000000000000000000000G"
ALIAS = "art://demo/run_00000000000000000000000001/stats.ab_test.profile/result"

# the kinds of the §8.3 table, with a valid example of each
VALID = {
    "artifact.registered": {"alias": ALIAS, "sha256": sha("a"), "kind": "result.json", "size": 12, "revision": 1, "attempt": 1,
                            "previous_sha256": None},
    "budget.reserved": {"call_key": KEY, "issue": 1, "kind": "llm_usd", "qty": "0.05000000", "used": "0.05000000",
                        "cap": "3.00000000"},
    "budget.warning_80": {"kind": "llm_usd", "scope": "run", "used": "2.50000000", "cap": "3.00000000"},
    "step.started": {"revision": 1, "attempt": 1, "resource": "batch"},
    "run.fenced": {"epoch": 1, "current_epoch": 2, "worker": "worker@host:123", "at": "issue", "call_key": KEY},
    "call.reissued_uncommitted": {"call_key": KEY, "prior_epoch": 1, "prior_issue": 1, "issue": 2},
    "llm.call": {**record().model_dump(), "call_key": KEY, "issue": 1},
    # M2b (docs/contracts/M2b.md §4)
    "step.queued": {"revision": 1, "attempt": 1, "resource": "batch", "reason": "global_slot"},
    "step.slot_acquired": {"revision": 1, "attempt": 1, "resource": "batch"},
    "run.claimed": {"epoch": 2, "worker": "worker@host:123", "previous_epoch": 1},
    "step.completed": {"revision": 1, "attempt": 1, "resource": "interactive", "duration_ms": 1200,
                       "outputs": [{"name": "answer", "alias": ALIAS, "sha256": sha("o")}]},
    "step.failed": {"revision": 1, "attempt": 1, "resource": "interactive", "duration_ms": 30,
                    "error": {"failure": "error", "message": "tier_unavailable:T2"}},
    "step.cancelled": {"revision": 1, "attempt": 2, "resource": "batch", "duration_ms": None,
                       "error": {"failure": "cancelled", "message": "cancelled: owner"}},
    "run.planned": {"revision": 1, "digest": sha("p"), "reason": "intake"},
    "run.classified": {"tier": "T0", "confidence": 0.9},
    "service.degraded": {"service": "noetrix", "reason": "unavailable"},
    "service.recovered": {"service": "host_snapshot", "reason": "stale"},
    # M3b (docs/contracts/M3b.md section 3)
    "gate.opened": {"gate_id": GATE, "gate_kind": "approve_l2", "revision": 1, "owner_attempt": None, "payload_sha256": sha("g"),
                    "default_action": "reject", "deadline_at": "2026-11-07T10:00:00+00:00"},
    "gate.decided": {"gate_id": GATE, "gate_kind": "approve_l2", "action": "approve", "decided_by": "owner:42",
                     "payload_sha256": sha("g")},
    "gate.expired": {"gate_id": GATE, "gate_kind": "confirm_l4", "action": "reject"},
    "gate.cancelled": {"gate_id": GATE, "gate_kind": "review", "reason": "attempt cancelled"},
    "question.asked": {"question_id": "q_1", "batch_id": "b_1", "owner_attempt": 1, "default_option": "yes", "deadline_at": None},
    "question.answered": {"question_id": "q_1", "batch_id": "b_1", "option": "yes", "answered_by": "owner:42"},
    "question.defaulted": {"question_id": "q_1", "batch_id": "b_1", "option": "yes"},
    "question.cancelled": {"question_id": "q_1", "batch_id": "b_1", "reason": "run cancelled"},
    "tool.call": {"revision": 1, "attempt": 1, "call_seq": 1, "tool": "artifact.write", "level": "L1", "args_sha256": sha("t")},
    "tool.result": {"revision": 1, "attempt": 1, "call_seq": 1, "tool": "artifact.write", "status": "ok",
                    "output_sha256": sha("r")},
    "tool.refused": {"revision": 1, "attempt": 1, "call_seq": 2, "tool": "no such tool", "code": "unknown_tool", "message": "no"},
    "step.continued": {"revision": 1, "attempt": 1, "conversation": 2, "reason": "context_budget"},
    "step.quota_wait": {"revision": 1, "attempt": 1, "call_seq": 3, "role": "agent.step", "retry_in_s": 60},
    "budget.exhausted": {"revision": 1, "attempt": 1, "kind": "tokens", "used": 1000.0, "cap": 900.0},
    "check.pass": {"revision": 1, "attempt": 1, "check_id": "c1"},
    "check.warn": {"revision": 1, "attempt": 1, "check_id": "c1", "detail": "close"},
    "check.fail": {"revision": 1, "attempt": 1, "check_id": "c1", "detail": "bad"},
    "security.injection_suspect": {"revision": 1, "attempt": 1, "call_seq": 1, "tool": "web.fetch", "sha256": sha("i"),
                                   "pattern": "ignore_previous", "source": "check:stat.srm"},
    "step.ready": {"revision": 1, "attempt": 1},
    "step.retry": {"revision": 1, "attempt": 2, "previous_attempt": 1, "failure": "error"},
    "step.skipped": {"revision": 1, "attempt": 1, "reason": "branch rejected"},
    "step.degraded": {"revision": 1, "attempt": 1, "degradation": "head_tail_truncation"},
    "plan.revision_proposed": {"revision": 2, "digest": sha("p"), "parent_revision": 1, "reason": "replan"},
    "plan.revision_applied": {"revision": 2, "digest": sha("p")},
    "plan.locked": {"revision": 2, "digest": sha("p")},
    # M4b (docs/contracts/M4b.md section 2)
    "sandbox.queued": {"kernel_id": None, "profile": "small", "mem": 2147483648, "reason": "project_busy"},
    "sandbox.kernel_started": {"kernel_id": "k1", "profile": "medium", "mem": 4294967296},
    "sandbox.oom": {"kernel_id": "k1", "profile": "small", "mem": 2147483648, "mem_peak": 2147000000, "oom_cause": "limit",
                    "next_profile": "medium"},
    "sandbox.timeout": {"kernel_id": "k1", "profile": "small", "timeout_s_used": 120},
    "sandbox.measurement_invalid": {"kernel_id": "k1", "invalid": [{"field": "cpu_s", "value": "nan"}]},
    "sandbox.cpu_unattributed": {"kernel_id": "k1", "cpu_s_between": 0.5,
                                 "prev_execute": {"run_id": "run_00000000000000000000000001", "step_id": "viz.chart.plot",
                                                  "attempt": 1}},
    "step.progress": {"revision": 2, "attempt": 1, "note": "reading the data"},
    "artifact.published": {"alias": "sales_chart", "sha256": sha("a"), "published_path": "outputs/sales_chart.png"},
    # M5a (docs/contracts/M5a.md section 2)
    "critic.verdict": {"revision": 1, "attempt": 1, "stage": "results", "status": "revise", "score": 0.6, "rubric": "ab.v1",
                       "flags": ["missing_dimension"], "verdict_sha256": sha("v")},
    "plan.deviation": {"revision": 2, "gate_id": GATE, "field": "hypotheses.H1.family", "locked": "welch_t",
                       "proposed": "mann_whitney_u", "reason": "heavy tails", "acknowledged_by": "owner:1"},
    # M7 Revision 14 (docs/contracts/M7.md section 32.9; UX-9)
    "data.rows_viewed": {"project_id": "demo", "sha256": sha("t"), "n_rows_shown": 20},
    # M6 (docs/contracts/M6.md section 9.1; Erratum 3, W0k-b2a)
    "knowledge.route_decided": {"sub_question": "q1", "kind": "method", "route": "noetrix", "reason": "the vault covers methods",
                                "classified_by": "declared", "attempt_index": 0, "bundle_id": "eb_" + "0" * 26},
    "knowledge.evidence_added": {"bundle_id": "eb_" + "0" * 26, "bundle_sha256": sha("b"), "sub_question": "q1",
                                 "route": "noetrix", "coverage": "covered", "confidence": "high", "items": 2, "citable": 2,
                                 "warnings": [], "dropped": {}},
    "knowledge.conflict": {"bundle_id": "eb_" + "0" * 26, "bundle_sha256": sha("b"), "conflict_id": "c1", "rule": "method",
                           "status": "open", "items": ["nx001", "wb001"], "winner": None, "note": ""},
    "knowledge.argus_progress": {"argus_run_id": "r1", "stage": "researching", "status": "running", "seq": 3, "eta_s": 600.0,
                                 "exa_usd": None},
    # M8 (docs/contracts/M8.md section 2.10; Revision 8 item 21.1.4)
    "eta.updated": {"revision": 1, "p50_s": 200.0, "p80_s": 420.0, "basis": "prior", "n": 0, "owner_wait": False,
                    "method": "monte_carlo", "step": None, "queue_s": 0.0, "seed": 1, "draws": 1000},
}
KINDS = list(VALID)


def schema_file(kind: str) -> Path:
    return SCHEMAS / f"event_{kind.replace('.', '_')}.v1.json"


# every model with a schema file here: the data of each kind, and the row of the event stream
SCHEMA_MODELS = {**{schema_file(kind): EVENT_MODELS[kind] for kind in KINDS}, SCHEMAS / "event_row.v1.json": EventRow}


def serialise(schema: dict) -> bytes:
    return (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def test_there_is_one_model_for_each_kind_of_the_table_and_each_is_a_registered_kind():
    assert set(EVENT_MODELS) == set(VALID) and set(EVENT_MODELS) <= set(load_event_kinds())
    assert EVENT_MODELS["artifact.registered"] is ArtifactRegistered and EVENT_MODELS["budget.reserved"] is BudgetReserved
    assert EVENT_MODELS["budget.warning_80"] is BudgetWarning80 and EVENT_MODELS["step.started"] is StepStarted
    assert EVENT_MODELS["run.fenced"] is RunFenced and EVENT_MODELS["call.reissued_uncommitted"] is CallReissuedUncommitted
    assert EVENT_MODELS["llm.call"] is LlmCall


@pytest.mark.parametrize("kind", KINDS)
def test_a_valid_example_validates(kind):
    EVENT_MODELS[kind].model_validate(VALID[kind])


@pytest.mark.parametrize("kind", KINDS)
def test_an_unknown_field_is_refused(kind):
    with pytest.raises(ValidationError, match="surprise"):
        EVENT_MODELS[kind].model_validate({**VALID[kind], "surprise": 1})


@pytest.mark.parametrize("kind", KINDS)
def test_a_missing_required_field_is_refused_and_a_defaulted_one_is_not(kind):
    model = EVENT_MODELS[kind]
    for name, field in model.model_fields.items():
        data = {k: v for k, v in VALID[kind].items() if k != name}
        if field.is_required():
            with pytest.raises(ValidationError, match=name):
                model.model_validate(data)
        else:
            model.model_validate(data)


@pytest.mark.parametrize(("kind", "change"), [
    ("artifact.registered", {"sha256": "ABC"}), ("artifact.registered", {"sha256": "g" * 64}),
    ("artifact.registered", {"alias": "art://demo/sha256/" + "a" * 64}), ("artifact.registered", {"alias": "result"}),
    ("artifact.registered", {"kind": "result.csv"}), ("artifact.registered", {"size": -1}),
    ("artifact.registered", {"previous_sha256": "abc"}), ("artifact.registered", {"revision": -1}),
    ("budget.reserved", {"qty": 0.05}), ("budget.reserved", {"qty": "1e-8"}), ("budget.reserved", {"used": "-1"}),
    ("budget.reserved", {"cap": ""}), ("budget.reserved", {"issue": 0}), ("budget.reserved", {"call_key": "abc"}),
    ("budget.reserved", {"kind": "LLM"}),
    ("budget.warning_80", {"scope": "week"}), ("budget.warning_80", {"used": 2.5}),
    ("step.started", {"resource": "cpu"}), ("step.started", {"revision": 0}), ("step.started", {"attempt": 0}),
    ("run.fenced", {"at": "later"}), ("run.fenced", {"current_epoch": None}), ("run.fenced", {"worker": ""}),
    ("run.fenced", {"call_key": "abc"}), ("run.fenced", {"epoch": -1}),
    ("call.reissued_uncommitted", {"issue": 0}), ("call.reissued_uncommitted", {"prior_issue": 0}),
    ("call.reissued_uncommitted", {"call_key": "z" * 64}),
    ("llm.call", {"usd": -0.1}), ("llm.call", {"usd": float("nan")}), ("llm.call", {"extra": []}), ("llm.call", {"ok": "maybe"}),
    ("llm.call", {"prompt_tokens": -1}), ("llm.call", {"issue": 0}), ("llm.call", {"call_key": "abc"}),
    ("data.rows_viewed", {"n_rows_shown": 0}), ("data.rows_viewed", {"sha256": "abc"}),
    ("data.rows_viewed", {"project_id": "Demo Project"}),
])
def test_a_value_outside_the_contracts_type_is_refused(kind, change):
    with pytest.raises(ValidationError):
        EVENT_MODELS[kind].model_validate({**VALID[kind], **change})


@pytest.mark.parametrize(("kind", "change"), [
    ("artifact.registered", {"previous_sha256": sha("b")}), ("artifact.registered", {"size": 0, "revision": 0, "attempt": 0}),
    ("budget.reserved", {"qty": "5"}), ("budget.reserved", {"qty": "0.00000001"}),
    ("budget.warning_80", {"scope": "step"}), ("budget.warning_80", {"scope": "day"}), ("budget.warning_80", {"scope": "month"}),
    ("step.started", {"resource": "gpu"}),
    ("run.fenced", {"epoch": None, "call_key": None, "at": "start_step"}), ("run.fenced", {"at": "commit"}),
    ("run.fenced", {"at": "error", "current_epoch": 0}),
    ("llm.call", {"ok": False, "error": "boom", "usd": 0.0, "retry_reason": "transient", "extra": {"sources": [{"t": "x"}]}}),
])
def test_values_the_emitters_can_produce_are_accepted(kind, change):
    EVENT_MODELS[kind].model_validate({**VALID[kind], **change})


def test_llm_call_is_a_call_record_plus_call_key_and_issue():
    names = {f.name for f in dataclasses.fields(CallRecord)}
    assert set(LlmCall.model_fields) == names | {"call_key", "issue"}


def test_llm_call_accepts_the_dump_of_a_default_record_and_of_a_record_from_before_a_field_was_added():
    bare = CallRecord(role="chat.answer", tier="cheap", profile="test", provider="p1", requested_model="m1", served_model="",
                      routed_via="")
    dump = {**bare.model_dump(), "call_key": KEY, "issue": 1}
    assert LlmCall.model_validate(dump).model_dump(exclude={"call_key", "issue"}) == bare.model_dump()
    required = {"role", "tier", "profile", "provider", "requested_model", "served_model", "routed_via", "call_key", "issue"}
    assert {name for name, f in LlmCall.model_fields.items() if f.is_required()} == required
    LlmCall.model_validate({name: dump[name] for name in required})              # every defaulted field may be absent


def test_a_model_is_frozen():
    model = StepStarted.model_validate(VALID["step.started"])
    with pytest.raises(ValidationError, match="frozen"):
        model.attempt = 2


def test_the_publishers_publish_conflict_event_validates_and_a_path_is_bounded():      # M4b Revision 28
    model = EVENT_MODELS["service.degraded"]
    data = {"service": "publisher", "reason": "publish_conflict", "path": "stats.analyse/report.md"}
    assert model.model_validate(data).path == "stats.analyse/report.md"
    assert model.model_validate({"service": "publisher", "reason": "publish_conflict", "path": "manifest.json"}).path
    assert model.model_validate(VALID["service.degraded"]).path is None
    with pytest.raises(ValidationError):
        model.model_validate({**data, "path": "x" * 301})


# --- the JSON Schemas -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", SCHEMA_MODELS, ids=lambda path: path.name)
def test_schema_file_is_the_generated_one(path):
    expected = serialise(SCHEMA_MODELS[path].model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def _belongs_to_a_registered_kind(path: Path, kinds) -> bool:
    """``event_row``; ``event_<kind>`` for a kind of ``kinds.d`` (dots as underscores); or a family's ``event_<prefix>_<field>``,
    where ``<field>`` is a property of the file's own schema and registered kinds start with ``<prefix>.`` (``event_run_status``:
    the data of ``run.started`` ... ``run.cancelled``). M2a decision B-36."""
    if path.name == "event_row.v1.json" or path in {schema_file(kind) for kind in kinds}:
        return True
    prefix, _, field = path.name.removeprefix("event_").removesuffix(".v1.json").partition("_")
    properties = json.loads(path.read_text(encoding="utf-8")).get("properties", {})
    return bool(field) and field in properties and any(kind.startswith(prefix + ".") for kind in kinds)


def test_no_other_event_schema_file_exists():
    kinds = load_event_kinds()
    assert [p.name for p in sorted(SCHEMAS.glob("event_*.v1.json")) if not _belongs_to_a_registered_kind(p, kinds)] == []


def test_an_event_schema_file_of_no_registered_kind_is_refused(tmp_path):
    kinds = load_event_kinds()
    for name, properties in (("event_nope_kind.v1.json", {"kind": {}}),       # no registered kind starts with "nope."
                             ("event_run_bogus.v1.json", {"status": {}}),     # "bogus" is not a property of its schema
                             ("event_run.v1.json", {"run": {}})):             # neither a kind nor a family
        path = tmp_path / name
        path.write_text(json.dumps({"properties": properties}), encoding="utf-8")
        assert not _belongs_to_a_registered_kind(path, kinds), name


def test_the_event_row_schema_describes_every_column_of_the_stream():
    schema = EventRow.model_json_schema()
    assert set(schema["required"]) == set(schema["properties"]) == set(EventRow.model_fields)
    assert schema["properties"]["ts"]["format"] == "date-time"
    assert schema["properties"]["level"]["enum"] == ["debug", "info", "warn", "error"]


@pytest.mark.parametrize("path", SCHEMA_MODELS, ids=lambda path: path.name)
def test_the_schemas_forbid_extra_properties_hold_no_non_ascii_text_and_end_with_one_newline(path):
    schema = SCHEMA_MODELS[path].model_json_schema()
    assert schema["additionalProperties"] is False and set(schema["required"]) <= set(schema["properties"])
    data = serialise(schema)
    assert data.endswith(b"}\n") and not data.endswith(b"\n\n") and b"\r" not in data
    json.loads(data)
