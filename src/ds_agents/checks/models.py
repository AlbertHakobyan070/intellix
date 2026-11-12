"""The pure models the checks, the runtime seam and the critic share (docs/contracts/M5a.md 6.1, 6.4, 6.6, 7.7, 11.2-11.3).

Contract:
- Pure pydantic over ``plan.ir`` (M3a section 1's pure): no I/O, no clock, no imports of ``engine``, ``policy`` or ``llm``.
  The runtime, ``schedule()``/``state.py``, ``policy/data_policy.py`` (FILTER_V2) and ``agents/critic.py`` import one
  definition from here, so no package waits on a later one. ``agents/critic.py`` re-exports the critic's models.
- ``prereg_projection(p)`` is the ``prereg`` member a confirmatory step's ``result.json`` echoes (section 6.4).
- ``deviation_paths(p)`` maps each path ``stat.prereg_followed`` compares (and so a ``prereg.deviate`` may change) to its current
  value; ``overlay(p, refs)`` applies approved ``DeviationRef`` decisions to ``p`` and raises ``DeviationError`` (a message that
  never holds a proposed value) for any ref it cannot apply (Revision 13 ruling 2). Both exist once, here.
- ``PLATFORM_CHECK_IDS`` is the id set of section 6.4's table (a pack can never declare one, M5-D24); ``CHECK_ERROR_CODES``
  are the named ``error`` messages that pass FILTER_V2 under ``cloud_ok`` and ``redacted`` (section 7.7, Revision 7).
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError

from ds_agents.plan.canonical import jcs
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
    "CriticRef", "CriticVerdict", "DeviationError", "DeviationRef", "GroundingReport", "GroundingVerdict", "JudgeDimension",
    "JudgeIdentity", "ResolvedSource", "StepClaim", "StepClaims", "deviation_paths", "overlay", "prereg_projection"]

PLATFORM_CHECK_IDS: frozenset[str] = frozenset({
    "report.numbers_traced", "report.citations_resolve", "report.claims_cited", "report.sections_present",
    "report.limitations_present", "report.prereg_adherence", "report.why_not_present", "schema.json",
    "schema.method_choice_within_options", "schema.scheme_matches_choice", "stat.method_matches_choice",
    "stat.prereg_followed", "repro.seeded"})

CHECK_ERROR_CODES: frozenset[str] = frozenset({
    "checks_kernel_unavailable", "checks_payload_too_large", "checks_output_invalid", "no_time_column", "unparseable_time",
    "embargo_unit_mismatch", "ratios_need_arm_names"})

PREREG_PLAN_ONLY = ("exploratory_allowed", "outcome_blind_profile")   # plan-level facts no cell echoes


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


_STEPS_REF = re.compile(r"\$steps(?:\.[a-z_][a-z0-9_]*)+")  # a copy of engine/state.py:66 (not importable here)
_HYPOTHESIS_FIELDS = ("claim", "family", "sided", "alpha")


class DeviationError(ValueError):
    """A deviation that cannot be overlaid. The message is "<field>: <reason>", or the fixed "not a deviable path"; it never
    holds a proposed value or str(ValidationError)."""


def _holds_ref(value: Any) -> bool:
    if isinstance(value, str):
        return _STEPS_REF.fullmatch(value) is not None
    if isinstance(value, dict):
        return any(_holds_ref(v) for v in value.values())
    if isinstance(value, list | tuple):
        return any(_holds_ref(v) for v in value)
    return False


def deviation_paths(p: Preregistration) -> dict[str, Json]:
    """Every path ``stat.prereg_followed`` compares, with its current value (``p.model_dump(mode="json")``'s, as
    ``state._flat`` holds it); a path whose value holds a whole ``$steps`` reference is not locked yet and is left out."""
    d = p.model_dump(mode="json")
    paths: dict[str, Json] = {k: d[k] for k in prereg_projection(p) if k not in ("hypotheses", "locked")}
    if p.hypotheses:
        paths["alpha"] = d["alpha"]
    paths.update({f"locked.{k}": v for k, v in d["locked"].items()})
    for h in d["hypotheses"]:
        paths.update({f"hypotheses.{h['id']}.{f}": h[f] for f in _HYPOTHESIS_FIELDS})
    return {k: v for k, v in paths.items() if not _holds_ref(v)}


def _leaf(d: dict[str, Any], field: str) -> tuple[dict[str, Any], str]:
    """The container and key that hold ``field`` in the dump ``d`` (``field`` passed ``deviation_paths``)."""
    if field.startswith("locked."):
        return d["locked"], field.removeprefix("locked.")
    if field.startswith("hypotheses."):
        hid, key = field.removeprefix("hypotheses.").split(".", 1)
        return next(h for h in d["hypotheses"] if h["id"] == hid), key
    return d, field


def overlay(p: Preregistration, refs: Sequence[DeviationRef]) -> Preregistration:
    """``p`` with each approved deviation of ``refs`` applied (Revision 13 ruling 2); pure, ``overlay(p, ()) == p``. Per ref, in
    order, the first failing check raises ``DeviationError``: not a deviable path, not approved, repeated, holds a reference; then
    the set value must validate as a ``Preregistration`` and survive it unchanged (a lax coercion is ``coerced``)."""
    refs = tuple(refs)                                          # read three times: a one-shot iterable would skip the checks
    allowed = deviation_paths(p)
    seen: set[str] = set()
    for ref in refs:
        if ref.field not in allowed:
            raise DeviationError("not a deviable path")        # names no field: it may hold model text
        if ref.decision != "approved":
            raise DeviationError(f"{ref.field}: not approved")
        if ref.field in seen:
            raise DeviationError(f"{ref.field}: repeated")
        seen.add(ref.field)
        if _holds_ref(ref.proposed):
            raise DeviationError(f"{ref.field}: holds a reference")
    d = p.model_dump(mode="json")
    out = p
    for ref in refs:
        container, key = _leaf(d, ref.field)
        container[key] = ref.model_dump(mode="json")["proposed"]
        try:
            out, reason = Preregistration.model_validate(d), None   # lax: strict refuses the lists Frozen hands to tuple fields
        except ValidationError as e:
            reason = e.errors()[0]["msg"]
        if reason is not None:                                  # raised outside the except: no ValidationError (which holds
            raise DeviationError(f"{ref.field}: {reason}")      # the proposed value) is chained as its context
    dumped = out.model_dump(mode="json")
    for ref in refs:
        container, key = _leaf(dumped, ref.field)
        if jcs(container[key]) != jcs(ref.model_dump(mode="json")["proposed"]):
            raise DeviationError(f"{ref.field}: coerced")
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
