"""M6-2 `evidence.run_bundles` (docs/contracts/M6.md section 3.4, "What the grounding pass calls"; section 3.6): every output of
an attempt in the given revisions whose `producer` is set, cited or not. Also Erratum 3 section 19.1 item 3's warning code
`conflict_uncitable` and its bundle golden. Pure and hermetic."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from ds_agents.engine.program import AttemptRow, RunSnapshot
from ds_agents.events.models import OutputEntry
from ds_agents.knowledge.evidence import run_bundles

RUN = "run_01JC000000000000000000000A"
NOW = datetime(2026, 11, 1, tzinfo=UTC)


def out(name: str, hexchar: str, producer: str | None = None) -> OutputEntry:
    return OutputEntry(name=name, alias=f"art://demo/{RUN}/demo.step/{name}", sha256=hexchar * 64, producer=producer)  # type: ignore[arg-type]


def row(step: str, *outputs: OutputEntry, revision: int = 1, number: int = 1) -> AttemptRow:
    return AttemptRow(revision=revision, step_id=step, attempt=number, status="succeeded", step_key="k" * 64, resource="batch",
                      substrate_ref=f"{RUN}:{step}:{number}", outputs=outputs, error=None, started_at=NOW, finished_at=NOW)


RUN_SNAP = RunSnapshot(run_id=RUN, project_id="demo", tier="T2", title="t", status="running", drain_requested=False,
                       draining_mode=None, data_policy="cloud_ok", engines_profile="test", engines_snapshot=None, request={},
                       last_seq=1, driver_epoch=1, now=NOW, revision=None, attempts=(), attached=frozenset())


def snap(*rows: AttemptRow) -> RunSnapshot:
    return replace(RUN_SNAP, attempts=rows)


def test_every_producer_stamped_output_is_a_bundle_sorted_and_unique_and_nothing_else_is():
    run = snap(row("research", out("evidence_b", "b", "knowledge.program"), out("evidence_a", "a", "knowledge.program")),
               row("lookup", out("found", "c", "evidence.write"), out("note", "d")),       # an artifact.write: no producer
               row("argus", out("evidence_lit", "e", "argus.research")),
               row("again", out("evidence_a", "a", "knowledge.program")))                   # the same bytes: one bundle
    assert run_bundles(run, {1}) == ("a" * 64, "b" * 64, "c" * 64, "e" * 64)


def test_only_the_given_revisions_count_so_a_locked_parent_is_included_only_when_passed():
    run = snap(row("research", out("evidence_a", "a", "knowledge.program"), revision=1),
               row("research", out("evidence_a", "b", "knowledge.program"), revision=2))
    assert run_bundles(run, {2}) == ("b" * 64,)
    assert run_bundles(run, (2, 1)) == ("a" * 64, "b" * 64)
    assert run_bundles(run, ()) == ()


def test_a_run_with_no_stamped_output_has_no_bundles():
    assert run_bundles(snap(), {1}) == ()
    assert run_bundles(snap(row("analyze", out("result", "a"), out("evidence_x", "b"))), {1}) == ()


def test_conflict_uncitable_is_a_warning_code_with_its_banner():
    from typing import get_args

    from ds_agents.knowledge.evidence import BANNERS, WarningCode
    assert "conflict_uncitable" in get_args(WarningCode)
    assert BANNERS["conflict_uncitable"] == "A source that could not be verified disagreed; it is not cited"


def test_the_conflict_uncitable_golden_bundle_validates_against_the_schema_and_regenerates_byte_equal():
    # Erratum 3 section 19.1 item 6: a bundle golden that holds the new warning (the base golden is unchanged).
    import json

    from jsonschema import Draft202012Validator

    from ds_agents.knowledge.evidence import EvidenceBundle, banners_unstated, confidence
    from tests.knowledge.test_models import GOLDEN, SCHEMAS, bundle, check_file, doc, serialise

    items = [doc(flags=["conflict"]), doc(id="nx002", quote="Student's t test is always fine.", quote_verified=False)]
    built = EvidenceBundle.model_validate(bundle(items=items, warnings=["conflict_uncitable", "quote_unverified"],
                                                 confidence="medium"))
    assert built.confidence == confidence(built.coverage, built.items, built.conflicts) and built.conflicts == ()
    path = GOLDEN / "evidence_bundle_conflict_uncitable.v1.json"
    check_file(path, serialise(built.model_dump(mode="json")))
    Draft202012Validator(json.loads((SCHEMAS / "evidence_bundle.v1.json").read_text(encoding="ascii"))).validate(
        json.loads(path.read_bytes()))
    assert EvidenceBundle.model_validate_json(path.read_bytes()) == built
    assert banners_unstated("## Assumptions and limitations\n\nNone.\n", [built]) == ("conflict_uncitable", "quote_unverified")
