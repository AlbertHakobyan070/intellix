"""The pure models the checks, the runtime seam and the critic share (docs/contracts/M5a.md 6.1, 6.4, 6.6, 7.7, 11.2-11.3).

Contract:
- Pure pydantic over ``plan.ir`` (M3a section 1's pure): no I/O, no clock, no imports of ``engine``, ``policy`` or ``llm``.
  The runtime, ``schedule()``/``state.py``, ``policy/data_policy.py`` (FILTER_V2) and ``agents/critic.py`` import one
  definition from here, so no package waits on a later one. ``agents/critic.py`` re-exports the critic's models.
- ``prereg_projection(p)`` is the ``prereg`` member a confirmatory step's ``result.json`` echoes (section 6.4).
- ``deviation_paths(p)`` maps each path ``stat.prereg_followed`` compares (and so a ``prereg.deviate`` may change) to its current
  value; ``overlay(p, refs)`` applies approved ``DeviationRef`` decisions to ``p`` and raises ``DeviationError`` (a message that
  never holds a proposed value) for any ref it cannot apply (Revision 13 ruling 2). Both exist once, here.
- ``unlocked_paths(p)`` is the set of paths ``deviation_paths`` leaves out because their value still holds a whole ``$steps``
  reference; ``drop_paths(projection, paths)`` is a new projection without those paths, which ``stat.prereg_followed`` removes
  from both sides of its comparison (Revision 16, M5-2 ruling 19).
- ``PLATFORM_CHECK_IDS`` is the id set of section 6.4's table (a pack can never declare one, M5-D24) and
  ``PLATFORM_CHECK_DEFAULTS`` (read-only) its ``(on_fail_default, blocking_default)`` per id, which ``plan/catalogue.py``
  registers (Revision 16, M5-2 ruling 5); ``CHECK_ERROR_CODES`` are the named ``error`` messages that pass FILTER_V2 under
  ``cloud_ok`` and ``redacted`` (section 7.7, Revision 7). ``CHECK_FINDING_CODES``, ``AGGREGATE_KEYS`` and the grammar
  ``FINDING`` (Revision 22, R22.1-R22.2) are what FILTER_V3 lets through of a ``<code>[ (<key>=<int>, ...)][: <tail>]`` message.
- A verdict is consistent by construction (Revision 18, M5-4 ruling 36): a ``GroundingVerdict`` is ``pass`` only when every list
  of every report, ``not_reviewed``, ``overridden`` and ``warned`` are empty, and a ``CriticVerdict`` is ``unreviewed`` only with
  ``score`` None; anything else is a ``ValidationError``, when built and when read back. ``warned`` (M5-4 ruling 11) holds what
  was flagged without blocking; ``overridden`` holds the owner's overrides only.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import Field, ValidationError, model_validator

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
    "AGGREGATE_KEYS", "CHECK_ERROR_CODES", "CHECK_FINDING_CODES", "FINDING", "PLATFORM_CHECK_DEFAULTS", "PLATFORM_CHECK_IDS",
    "PREREG_PLAN_ONLY", "CheckOutcome", "CheckResult",
    "ChecksReport", "CriticFinding", "CriticRef", "CriticVerdict", "DeviationError", "DeviationRef", "GroundingReport",
    "GroundingVerdict", "JudgeDimension", "JudgeIdentity", "ResolvedSource", "StepClaim", "StepClaims", "deviation_paths",
    "drop_paths", "overlay", "prereg_projection", "unlocked_paths"]

PLATFORM_CHECK_IDS: frozenset[str] = frozenset({
    "report.numbers_traced", "report.citations_resolve", "report.claims_cited", "report.sections_present",
    "report.limitations_present", "report.prereg_adherence", "report.why_not_present", "schema.json",
    "schema.method_choice_within_options", "schema.scheme_matches_choice", "stat.method_matches_choice",
    "stat.prereg_followed", "repro.seeded"})

PLATFORM_CHECK_DEFAULTS: Mapping[str, tuple[OnFail, bool]] = MappingProxyType({   # section 6.4's last column
    "report.numbers_traced": ("retry", True), "report.citations_resolve": ("retry", True), "report.claims_cited": ("retry", True),
    "report.sections_present": ("retry", True), "report.limitations_present": ("retry", True),
    "report.prereg_adherence": ("gate", True), "report.why_not_present": ("retry", True), "schema.json": ("retry", True),
    "schema.method_choice_within_options": ("retry", True), "schema.scheme_matches_choice": ("gate", True),
    "stat.method_matches_choice": ("retry", True), "stat.prereg_followed": ("gate", True), "repro.seeded": ("warn", False)})

CHECK_ERROR_CODES: frozenset[str] = frozenset({
    "checks_kernel_unavailable", "checks_payload_too_large", "checks_output_invalid", "no_time_column", "unparseable_time",
    "embargo_unit_mismatch", "ratios_need_arm_names",
    "target_missing", "target_empty", "target_constant", "columns_not_unique",    # fe.leakage (M5-7, M5b Revision 12)
    "columns_invalid",                                                             # dq.pii_scan (M5-7)
    "key_missing", "arms_missing", "family_missing", "family_invalid", "method_unsupported", "spec_invalid",  # M5b Rev 13 C10
    "rule_unknown", "column_missing", "metric_not_numeric",
    "holdout_keys_invalid", "split_side_empty", "purged_keys_invalid",                  # ml.validation_design, M5b Rev 14 T4
    "metrics_invalid", "metric_unsupported", "feature_report_invalid", "explanations_invalid", "keys_invalid",  # M5b Rev 17
    "freq_invalid", "value_not_numeric", "diagnostics_invalid", "backtest_invalid", "choice_invalid",            # M5b Rev 18
    "forecast_invalid", "forecast_checks_invalid", "metric_undefined", "lags_too_few"})                          # ts packs

# M5a Revision 22 (R22.1): the named fail/warn findings that may pass FILTER_V3 under cloud_ok and redacted; a pack adds a code
# by a revision. A code never names a column, a label, a value, a file or a row.
CHECK_FINDING_CODES: frozenset[str] = frozenset({
    "limitations_missing", "limitations_empty",                                                 # report.limitations_present
    "unit_of_analysis_missing", "limitations_bullets_few", "limitations_bullet_empty",          # viz.limitations_present
    "descriptive_only_missing", "deviation_unnamed", "smallest_group_unstated", "hexbin_counts_unstated"})
AGGREGATE_KEYS: frozenset[str] = frozenset({"n", "failed", "missing", "expected", "found"})
FINDING = re.compile(                       # R22.2's grammar, used with fullmatch; ASCII digits only (no Unicode digits)
    r"(?P<code>[a-z][a-z0-9_]{0,63})"
    r"(?: \((?P<aggs>[a-z]{1,16}=[0-9]{1,9}(?:, [a-z]{1,16}=[0-9]{1,9}){0,4})\))?"
    r"(?P<tail>: .*)?",
    re.ASCII | re.DOTALL)

PREREG_PLAN_ONLY = ("exploratory_allowed", "outcome_blind_profile",   # plan-level facts no cell echoes and no deviation
                    "rows_seen_before_lock")                          # overlays (M7 §32.9: the owner's fact; wave 25b)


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


def _paths(p: Preregistration) -> dict[str, Json]:
    """Every path of ``deviation_paths``' grammar with its current value, the ``$steps``-bound ones included."""
    d = p.model_dump(mode="json")
    paths: dict[str, Json] = {k: d[k] for k in prereg_projection(p) if k not in ("hypotheses", "locked")}
    if p.hypotheses:
        paths["alpha"] = d["alpha"]
    paths.update({f"locked.{k}": v for k, v in d["locked"].items()})
    for h in d["hypotheses"]:
        paths.update({f"hypotheses.{h['id']}.{f}": h[f] for f in _HYPOTHESIS_FIELDS})
    return paths


def deviation_paths(p: Preregistration) -> dict[str, Json]:
    """Every path ``stat.prereg_followed`` compares, with its current value (``p.model_dump(mode="json")``'s, as
    ``state._flat`` holds it); a path whose value holds a whole ``$steps`` reference is not locked yet and is left out."""
    return {k: v for k, v in _paths(p).items() if not _holds_ref(v)}


def unlocked_paths(p: Preregistration) -> frozenset[str]:
    """The paths ``deviation_paths`` leaves out: those whose value holds, at any depth, a string that is a whole ``$steps``
    reference (a skipped producer's fact is never locked, so its reference survives the lock; Revision 16, M5-2 ruling 19)."""
    return frozenset(k for k, v in _paths(p).items() if _holds_ref(v))


def drop_paths(projection: dict[str, Json], paths: Iterable[str]) -> dict[str, Json]:
    """A new ``projection`` without each of ``paths`` (``deviation_paths``' grammar): a top-level key, ``locked.<k>``, or key
    ``<f>`` of the hypothesis whose ``id`` is ``<id>`` for ``hypotheses.<id>.<f>``; an emptied ``locked`` stays ``{}``. A path the
    projection does not hold (a cell-written member may lack it) removes nothing. Pure: the input is unchanged and shares nothing
    with the result."""
    out = copy.deepcopy(projection)
    for path in paths:
        if path.startswith("locked."):
            locked = out.get("locked")
            if isinstance(locked, dict):
                locked.pop(path.removeprefix("locked."), None)
        elif path.startswith("hypotheses."):
            hid, key = path.removeprefix("hypotheses.").split(".", 1)
            hypotheses = out.get("hypotheses")
            for h in hypotheses if isinstance(hypotheses, list) else ():
                if isinstance(h, dict) and h.get("id") == hid:
                    h.pop(key, None)
        else:
            out.pop(path, None)
    return out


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
    id: Annotated[str, Field(pattern=r"^d[1-9][0-9]?$")]      # "d<#>": a row number from 1, no leading zero (M5-4 ruling 16)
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

    @model_validator(mode="after")
    def _unreviewed_has_no_score(self) -> Self:               # M5-4 ruling 36
        if self.status == "unreviewed" and self.score is not None:
            raise ValueError("an unreviewed verdict has no score")
        return self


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
    conflicts_hidden: tuple[str, ...] = ()                    # M6 §3.4, M6-D47: open conflict ids the report does not show
    banners_unstated: tuple[str, ...] = ()                    # M6-D44: warning codes whose banner the report does not state


class GroundingVerdict(Frozen):             # grounding_verdict.v1.json; the "grounding" output
    schema_v: Literal[1] = 1
    status: Literal["pass", "attention", "unreviewed"]
    reports: tuple[GroundingReport, ...]
    not_reviewed: tuple[StepIdStr, ...] = ()                  # each step once, in plan order (M5-4 ruling 29)
    overridden: tuple[str, ...] = ()                          # the owner's overrides only (section 11.3 step 4)
    warned: tuple[str, ...] = ()                              # "<step>:critic", "<step>:<check id>": flagged, non-blocking
    judge: JudgeIdentity | None                               # (M5-4 rulings 11 and 35)
    same_family: bool

    @model_validator(mode="after")
    def _pass_holds_nothing(self) -> Self:                    # M5-4 ruling 36: the report gate trusts `status`
        if self.status != "pass":
            return self
        for name in ("not_reviewed", "overridden", "warned"):
            if getattr(self, name):
                raise ValueError(f"a pass verdict has an empty {name}")
        for report in self.reports:
            for name in GroundingReport.model_fields:
                if name != "report" and getattr(report, name):
                    raise ValueError(f"a pass verdict has an empty {name} in every report")
        return self
