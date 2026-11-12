"""The pure models the checks, the runtime seam and the critic share (docs/contracts/M5a.md 6.1, 6.4, 6.6, 7.7, 11.2-11.3).

Contract:
- Pure pydantic over ``plan.ir`` (M3a section 1's pure): no I/O, no clock, no imports of ``engine``, ``policy`` or ``llm``.
  The runtime, ``schedule()``/``state.py``, ``policy/data_policy.py`` (FILTER_V2) and ``agents/critic.py`` import one
  definition from here, so no package waits on a later one. ``agents/critic.py`` re-exports the critic's models.
- ``prereg_projection(p)`` is the ``prereg`` member a confirmatory step's ``result.json`` echoes (section 6.4).
- ``PLATFORM_CHECK_IDS`` is the id set of section 6.4's table (a pack can never declare one, M5-D24); ``CHECK_ERROR_CODES``
  are the named ``error`` messages that pass FILTER_V2 under ``cloud_ok`` and ``redacted`` (section 7.7, Revision 7).
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from ds_agents.plan.ir import (
    CHECK_ID,
    Claim,
    Frozen,
    GateIdStr,
    Json,
    NameStr,
    NonNegInt,
    OnFail,
    PosInt,
    Preregistration,
    Sha256Str,
    StepIdStr,
    UnitFloat,
)

__all__ = [
    "CHECK_ERROR_CODES", "PLATFORM_CHECK_IDS", "PREREG_PLAN_ONLY", "CheckOutcome", "CheckResult", "ChecksReport", "CriticFinding",
    "CriticRef", "CriticVerdict", "DeviationRef", "GroundingReport", "GroundingVerdict", "JudgeDimension", "JudgeIdentity",
    "ResolvedSource", "StepClaim", "StepClaims", "prereg_projection"]

PLATFORM_CHECK_IDS: frozenset[str] = frozenset({
    "report.numbers_traced", "report.citations_resolve", "report.claims_cited", "report.sections_present",
    "report.limitations_present", "report.prereg_adherence", "report.why_not_present", "schema.json",
    "schema.method_choice_within_options", "schema.scheme_matches_choice", "stat.method_matches_choice",
    "stat.prereg_followed", "repro.seeded"})

CHECK_ERROR_CODES: frozenset[str] = frozenset({
    "checks_kernel_unavailable", "checks_payload_too_large", "checks_output_invalid", "no_time_column", "unparseable_time",
    "embargo_unit_mismatch", "ratios_need_arm_names"})

PREREG_PLAN_ONLY = ("guardrails", "exploratory_allowed", "outcome_blind_profile")   # plan-level facts no cell uses


def prereg_projection(p: Preregistration) -> dict[str, Json]:
    """What a confirmatory cell echoes as ``prereg`` (section 6.4): the authored fields, each hypothesis written in full with its
    effective alpha, the block ``alpha`` dropped, ``multiplicity`` and ``stop_rule`` present exactly when there are hypotheses."""
    out: dict[str, Json] = p.model_dump(mode="json", exclude_defaults=True)
    for key in (*PREREG_PLAN_ONLY, "alpha", "hypotheses", "multiplicity", "stop_rule"):
        out.pop(key, None)
    if p.hypotheses:
        out["hypotheses"] = [
            {"id": h.id, "claim": h.claim, "family": h.family, "sided": h.sided,
             "alpha": h.alpha if h.alpha is not None else p.alpha}
            for h in p.hypotheses]
        out["multiplicity"] = p.multiplicity
        out["stop_rule"] = p.stop_rule
    return out


# --- section 6.1: check results and the checks artifact ---------------------------------------------------------------------


class CheckResult(Frozen):                  # check_result.v1.json: what every check returns
    check_id: Annotated[str, Field(pattern=CHECK_ID)]
    status: Literal["pass", "warn", "fail", "error"]          # error: the check could not run (bad inputs)
    message: Annotated[str, Field(max_length=300)]            # one line, for cards and the critic; the only text a prompt sees
    details: dict[str, Json] = {}                             # every number the message quotes; journaled, never prompted
    citation: str = ""


class CheckOutcome(Frozen):
    check_id: str
    status: Literal["pass", "warn", "fail", "error", "skipped"]
    on_fail: OnFail                                           # the effective value (section 9.2)
    blocking: bool
    effect: Literal["passed", "warned", "fix_round", "gated", "aborted", "overridden", "rejected", "not_applicable"]
    message: Annotated[str, Field(max_length=300)]            # the checks.run-filtered message; raw text in the CAS
    result_sha256: Sha256Str | None                           # the CheckResult JSON in the CAS (None when skipped)


class CriticRef(Frozen):                    # {status, rubric, verdict_sha256} of the results pass
    status: Literal["pass", "revise", "fail", "unreviewed"]
    rubric: str
    verdict_sha256: Sha256Str


class DeviationRef(Frozen):                 # one prereg.deviate gate of the attempt
    gate_id: GateIdStr
    field: Annotated[str, Field(min_length=1, max_length=200)]
    decision: Literal["approved", "rejected"]
    proposed: Json                                            # DeviateArgs.proposed (bounded, section 7.5)


class ChecksReport(Frozen):                 # checks_report.v1.json; art://<p>/<run>/<step>/checks (section 7.4)
    schema_v: Literal[1] = 1
    step_id: StepIdStr
    attempt: PosInt
    outcomes: tuple[CheckOutcome, ...]                        # in the step's acceptance order, fix rounds' last outcome per id
    critic: CriticRef | None = None
    deviations: tuple[DeviationRef, ...] = ()
    injection_suspect: NonNegInt = 0                          # this attempt's security.injection_suspect events


# --- section 6.6: claims -----------------------------------------------------------------------------------------------------


class ResolvedSource(Frozen):
    ref: str                                                  # as the claim wrote it (CLAIM_SOURCE)
    sha256: Sha256Str | None                                  # what it resolved to; None when unresolved
    kind: Literal["artifact", "tool_result", "evidence"]
    locator: str = ""                                         # "/a/b" (RFC 6901), "" for the whole artifact, the evidence item id
    call_seq: PosInt | None = None                            # a tool_result's call in this attempt
    problem: str | None = None                                # why it did not resolve


class StepClaim(Frozen):
    claim: Claim
    sources: tuple[ResolvedSource, ...]


class StepClaims(Frozen):                   # step_claims.v1.json; art://<p>/<run>/<step>/claims (section 7.4)
    schema_v: Literal[1] = 1
    step_id: StepIdStr
    attempt: PosInt
    claims: tuple[StepClaim, ...]


# --- sections 11.2 and 11.3: the critic's verdicts ---------------------------------------------------------------------------


class JudgeIdentity(Frozen):                # {role, provider, model, family}
    role: Annotated[str, Field(min_length=1, max_length=128)]
    provider: Annotated[str, Field(min_length=1, max_length=128)]
    model: Annotated[str, Field(min_length=1, max_length=128)]
    family: Annotated[str, Field(min_length=1, max_length=128)]


class JudgeDimension(Frozen):
    id: Annotated[str, Field(pattern=r"^d[0-9]{1,2}$")]       # "d<#>"
    score: Literal[0, 0.5, 1]
    evidence: Annotated[str, Field(max_length=300)]           # a quote of what the judge read
    note: Annotated[str, Field(max_length=300)] = ""


class CriticFinding(Frozen):
    id: NameStr
    dimension: str | None
    severity: Literal["info", "minor", "major", "blocking"]
    text: Annotated[str, Field(max_length=500)]


class CriticVerdict(Frozen):                # critic_verdict.v1.json
    schema_v: Literal[1] = 1
    stage: Literal["plan", "results"]
    rubric: str
    status: Literal["pass", "revise", "fail", "unreviewed"]
    score: UnitFloat | None
    dimensions: tuple[JudgeDimension, ...] = ()
    findings: tuple[CriticFinding, ...] = ()
    judge: JudgeIdentity | None                               # None when unreviewed
    same_family: bool                                         # the judge's family equals a writer role's (D11's diversity rule)


class GroundingReport(Frozen):
    report: NameStr
    untraced: tuple[str, ...]
    unknown_anchors: tuple[str, ...]
    false_claims: tuple[str, ...]
    citations_unresolved: tuple[str, ...]
    unsupported: tuple[str, ...]
    partial: tuple[str, ...]
    unjudged: tuple[str, ...]
    request_literals: tuple[str, ...] = ()                    # section 6.5 rule 6 (c): kept only because the request has it


class GroundingVerdict(Frozen):             # grounding_verdict.v1.json; the "grounding" output
    schema_v: Literal[1] = 1
    status: Literal["pass", "attention", "unreviewed"]
    reports: tuple[GroundingReport, ...]
    not_reviewed: tuple[StepIdStr, ...] = ()
    overridden: tuple[str, ...] = ()
    judge: JudgeIdentity | None
    same_family: bool
