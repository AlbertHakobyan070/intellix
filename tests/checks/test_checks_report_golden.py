"""M5-2 ruling 10: `contracts/golden/checks_report.v1.json`, the `ChecksReport` golden (docs/contracts/M5a.md 6.1, 7.3 and 7.4).

One `ChecksReport` per `CheckOutcome` effect (the `not_applicable` one is the skipped outcome), plus one with a critic ref and
one with a deviation, each as its `jcs` text. The reports are written out by hand below; DSA_WRITE_SCHEMAS=1 rewrites the file
from them. Each case is replayed from the file: its text is the report's `jcs`, it parses back to the same report, and it
validates against contracts/schemas/checks_report.v1.json, so another language can read the format from the golden alone."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import get_args

import pytest
from jsonschema import Draft202012Validator

from ds_agents.checks.models import CheckOutcome, ChecksReport, CriticRef, DeviationRef
from ds_agents.plan.canonical import jcs

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "contracts" / "golden" / "checks_report.v1.json"
SCHEMA = ROOT / "contracts" / "schemas" / "checks_report.v1.json"
SHA = {c: c * 64 for c in "abcdef"}
SKIPPED = "not applicable (skip_when)"


def outcome(check_id: str, status: str, on_fail: str, effect: str, message: str, sha: str | None) -> CheckOutcome:
    return CheckOutcome(check_id=check_id, status=status, on_fail=on_fail, blocking=on_fail != "warn", effect=effect,
                        message=message, result_sha256=sha)


def report(*outcomes: CheckOutcome, **fields) -> ChecksReport:
    return ChecksReport(step_id="ab.analyze", attempt=1, outcomes=outcomes, **fields)


def cases() -> list[tuple[str, ChecksReport]]:
    return [
        ("passed", report(outcome("report.numbers_traced", "pass", "retry", "passed", "every number traces", SHA["a"]))),
        ("warned", report(outcome("repro.seeded", "warn", "warn", "warned",
                                  "1 sandbox.exec results hold the unseeded-generator note: seed every generator with DSA_RNG",
                                  SHA["b"]))),
        ("fix_round", report(outcome("report.sections_present", "fail", "retry", "fix_round", "missing ## Methods", SHA["c"]))),
        ("gated", report(outcome("stat.prereg_followed", "fail", "gate", "gated", "message withheld: data_policy cloud_ok",
                                 SHA["d"]))),
        ("aborted", report(outcome("leak.temporal_split", "error", "abort", "aborted", "checks_kernel_unavailable", SHA["e"]))),
        ("overridden", report(outcome("report.prereg_adherence", "fail", "gate", "overridden",
                                      "## Pre-registration does not name the primary metric", SHA["f"]))),
        ("rejected", report(outcome("schema.scheme_matches_choice", "fail", "gate", "rejected",
                                    'output split_spec: scheme "kfold" is not expanding_window_forward_chaining (row time)',
                                    SHA["a"]))),
        ("not_applicable_skipped", report(outcome("leak.feature_after_label", "skipped", "gate", "not_applicable", SKIPPED,
                                                  None))),
        ("a_critic_ref", report(outcome("report.claims_cited", "pass", "retry", "passed", "every claim cites a source", SHA["b"]),
                                critic=CriticRef(status="revise", rubric="skills/stats.test_selection/rubrics/ab.v1.md",
                                                 verdict_sha256=SHA["c"]))),
        ("a_deviation", report(outcome("stat.prereg_followed", "pass", "gate", "passed", "the prereg member is followed",
                                       SHA["d"]),
                               deviations=(DeviationRef(gate_id="gate_01JC000000000000000000000G", field="hypotheses.H1.alpha",
                                                        decision="approved", proposed=0.1),),
                               injection_suspect=1)),
    ]


def golden_document() -> dict:
    return {"source": "docs/contracts/M5a.md 6.1 and Revision 16's M5-2 ruling 10: one ChecksReport per CheckOutcome effect "
                      "(not_applicable is the skipped outcome), one with a critic ref and one with a deviation, each as the "
                      "RFC 8785 (jcs) text of its model_dump(mode=\"json\"). Written by hand in "
                      "tests/checks/test_checks_report_golden.py.",
            "cases": [{"name": name, "jcs": jcs(r.model_dump(mode="json")).decode("utf-8")} for name, r in cases()]}


def test_the_golden_holds_the_hand_written_reports():
    document = golden_document()
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        GOLDEN.write_bytes((json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii"))
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == document


def test_every_effect_has_its_report_and_the_names_are_unique():
    effects = [c.effect for _, r in cases() for c in r.outcomes]
    assert set(effects) == set(get_args(CheckOutcome.model_fields["effect"].annotation))
    assert len({name for name, _ in cases()}) == len(cases())


def _golden_cases() -> list[dict]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"] if GOLDEN.exists() else []


@pytest.mark.parametrize("case", _golden_cases(), ids=lambda c: c["name"])
def test_every_golden_report_reads_back_and_validates_against_the_schema(case):
    parsed = ChecksReport.model_validate_json(case["jcs"])
    assert jcs(parsed.model_dump(mode="json")).decode("utf-8") == case["jcs"]
    assert dict(cases())[case["name"]] == parsed
    validator = Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))
    assert list(validator.iter_errors(json.loads(case["jcs"]))) == []
