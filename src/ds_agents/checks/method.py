"""`stat.method_matches_choice` and `stat.prereg_followed` (docs/contracts/M5a.md 6.4 as Revision 16 amends it: M5-2 rulings 4,
18, 19 and 20, S3; Revision 13 rulings 2 and 25; M5-1 ruling 4), and the script's `DeviationRef` builder (ruling 18).

Contract:
- `stat.method_matches_choice` holds the pack function's evidence rules (ruling 4; the pack function,
  skills/stats.test_selection/checks/hypothesis_checks.py:233, stays where it is), for every choice. `args.choice` is a bare
  `tables.evaluate` record (ruling 11). P is the attempt's pre-registration overlaid with its approved deviations (a
  `DeviationError` is `error`; with no pre-registration no deviation applies). A family deviation applies when a hypothesis
  whose `family` in the plan's block is `selected.test`, or on a tie `chosen` when set, has another family in P; two that apply
  with different families are `error`. E, the expected test, is that family, else on a tie `chosen` when set, else
  `selected.test`. A tie is open when E is `tie`. F, the fallback, is absent on a tie and when `selected.fallback` is missing,
  `none` or `*`. Allowed `method_used`: `none` on an open tie; `none` or E on a settled tie; else `none`, E or F. `none` needs
  a `not_run_reason` of NOT_RUN: `tie` exactly on an open tie; `constant_sample` only for E in CONSTANT_SAMPLE_TESTS, with a
  `constant_value` that is a JSON number (never a boolean); `non_finite_no_fallback` never for E in CONSTANT_SAMPLE_TESTS with
  no F, never when E or F is the permutation test, never for E in ESTIMATE_ONLY, and only with `primary_statistic` present and
  null (and `fallback_statistic` too when F exists). F run instead of E needs a `fallback_reason` of FALLBACK:
  `non_finite_statistic` with `primary_statistic` present and null, or `zero_arm_total` only on a `rate_ratio` row with a value
  of the object `arm_totals` that is the number 0. On a settled tie run as E in NULL_VALUE_TESTS, the expected null is P's
  locked `null_value` when the block locks one, else `args.null_value`; a null one, or one not jcs-equal to the result's
  `null_value`, fails. Every authored `result.json` (declared order, `claims` and `checks` left out) that is an object with a
  top-level `method_used` is judged, each must pass and the message names the first failure; none carrying one fails. NOT_RUN,
  FALLBACK, CONSTANT_SAMPLE_TESTS, NULL_VALUE_TESTS and ESTIMATE_ONLY are the pack function's sets
  (tests/checks/test_platform_method.py holds them equal). E prints bare as a pinned-table literal and as `json.dumps` when a
  deviation's `proposed` gave it (M5-F ruling 18); the result's own values are never printed but as `json.dumps`, and
  `details` holds them.
- `prereg_followed(prereg, deviations, results, *, names=None)` is `stat.prereg_followed`'s one pure entry point (ruling 18):
  `results` are the bytes of the step's declared `result.json` outputs other than `claims` and `checks` (ruling 20), in declared
  order, None when unwritten; `names` are those outputs' names for the messages (positions when absent: the lead's script may
  omit them). It decodes each itself, at most `PROFILE_MAX_BYTES` and strictly (ruling 14), so the script and the check decode
  alike. A missing pre-registration is `error`, and so are a `DeviationError` and a result that cannot be decoded. With
  `unlocked = unlocked_paths(prereg)`, every `prereg` member, minus `unlocked` (ruling 19), must be jcs-equal as a whole to
  `prereg_projection(overlay(prereg, deviations))` minus `unlocked`; none carrying a member fails. A failure's `details` lists
  each path that differs (expected and found), is missing (expected) or is extra (found), by output and path (S3); the message
  names the paths, an extra one (a key the cell wrote) as `json.dumps`. The platform check reads the blobs and calls it.
  `rows_seen_before_lock` (M4b Revision 30 item 4, UX-9) is a fact about the owner, not an analysis choice: it is dropped from
  both sides before the comparison, so a result need not echo it and one that echoes any value is not an extra path.
- `deviation_refs(gates, *, run_id, step_id, attempt)` builds the checked attempt's approved `DeviationRef`s, in call order,
  from its deviation gates as `core.gates` stores them, `(gate id, GatePayload, GateDecision | None)`: a gate counts when its id
  is `gate_id(run_id, f"{step_id}:{attempt}:{seq}:deviation")` for a call seq up to `MAX_SEQ`, its decision is `approve` by a
  `decided_by` matching `^owner:[0-9]+$` (Revision 13 N7), and its body a `DeviationBody`, whose `field` and `proposed` it takes.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ds_agents.checks.models import (
    CheckResult,
    DeviationError,
    DeviationRef,
    drop_paths,
    overlay,
    prereg_projection,
    unlocked_paths,
)
from ds_agents.checks.registry import (
    CheckError,
    declared,
    line,
    output_json,
    overlaid,
    platform,
    platform_record,
    strict_json,
)
from ds_agents.engine.gates import DeviationBody
from ds_agents.engine.runtime import PROFILE_MAX_BYTES
from ds_agents.engine.state import gate_id
from ds_agents.plan.canonical import jcs

if TYPE_CHECKING:
    from ds_agents.checks.registry import PlatformInputs
    from ds_agents.engine.gates import GatePayload
    from ds_agents.plan.ir import GateDecision, Json, MethodChoice, Preregistration

__all__ = ["CONSTANT_SAMPLE_TESTS", "ESTIMATE_ONLY", "FALLBACK", "MAX_SEQ", "NOT_RUN", "NULL_VALUE_TESTS", "PERMUTATION",
           "deviation_refs", "prereg_followed"]

NOT_RUN = ("constant_sample", "non_finite_no_fallback", "tie")
FALLBACK = ("non_finite_statistic", "zero_arm_total")
CONSTANT_SAMPLE_TESTS = frozenset({"paired_t", "one_sample_t", "welch_t", "rm_anova_greenhouse_geisser"})
NULL_VALUE_TESTS = frozenset({"one_sample_t", "wilcoxon_signed_rank", "binomial_test", "sign_test", "poisson_exact_test"})
ESTIMATE_ONLY = frozenset({"wilson_interval_only", "median_order_statistic_ci_only", "garwood_interval_only"})
PERMUTATION = "brunner_munzel_studentized_permutation"
MAX_SEQ = 20_000                # ponytail: call seqs searched per attempt, far above any step's budgets; raise if one needs more
_CITATION = "M4b section 6.4 (the method actually run); Zimmerman 2004; Rasch, Kubinger & Moder 2011"
_EVIDENCE = ("not_run_reason", "constant_value", "primary_statistic", "fallback_statistic", "fallback_reason", "arm_totals",
             "null_value")
_OWNER = re.compile(r"owner:[0-9]+")


# --- stat.method_matches_choice (ruling 4) --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Choice:
    record: MethodChoice
    expected: str                   # E
    deviated: bool                  # E is a deviation's proposed value
    fallback: str | None            # F

    @property
    def open(self) -> bool:
        return self.record.tie and self.expected == "tie"

    @property
    def allowed(self) -> list[str]:
        if self.record.tie:
            return ["none"] if self.open else ["none", self.expected]
        return ["none", self.expected] + ([self.fallback] if self.fallback is not None else [])

    def show(self, test: str) -> str:
        return json.dumps(test) if self.deviated and test == self.expected else test


def _choice(record: MethodChoice, p: Preregistration | None, now: Preregistration | None) -> _Choice:
    test = record.selected.get("test")
    if test is None:
        raise CheckError("args.choice has no selected.test", "no_test", rule_id=record.rule_id)
    families: set[str] = set()
    if p is not None and now is not None:
        moved = {h.id: h.family for h in now.hypotheses}
        for h in p.hypotheses:
            if (h.family == test or (record.tie and record.chosen is not None and h.family == record.chosen)) \
                    and moved.get(h.id, h.family) != h.family:
                families.add(moved[h.id])
    if len(families) > 1:
        raise CheckError("two family deviations apply with different families", "deviation_conflict", families=sorted(families))
    fallback = record.selected.get("fallback")
    fallback = None if record.tie or fallback in (None, "none", "*") else fallback
    if families:
        return _Choice(record, families.pop(), True, fallback)
    return _Choice(record, record.chosen if record.tie and record.chosen is not None else test, False, fallback)


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _null(result: dict[str, Any], key: str) -> bool:
    return key in result and result[key] is None


def _judge(c: _Choice, res: dict[str, Any], null_value: Json, now: Preregistration | None) -> tuple[str, str] | None:
    """The first rule `res` breaks, as (code, message), in the pack function's order; None when it passes."""
    used, e, f = res["method_used"], c.expected, c.fallback
    if used == "none":
        reason = res.get("not_run_reason")
        if reason not in NOT_RUN:
            return "not_run_reason", f"no test ran without a not_run_reason in {', '.join(NOT_RUN)}"
        if (reason == "tie") != c.open:
            return "tie_reason", "not_run_reason tie is valid only, and always, on a tie left open"
        if reason == "constant_sample":
            if e not in CONSTANT_SAMPLE_TESTS:
                return "constant_sample", f"constant_sample is not a reason for {c.show(e)}"
            if not _number(res.get("constant_value")):
                return "constant_value", "constant_sample needs constant_value, the constant found, as a JSON number"
        if reason == "non_finite_no_fallback":
            if e in CONSTANT_SAMPLE_TESTS and f is None:
                return "constant_sample_owed", (f"a non-finite {c.show(e)} statistic is a constant sample: write constant_sample "
                                                "with constant_value")
            if PERMUTATION in (e, f):
                return "permutation", "the permutation test's statistic is mapped to finite values, so it always runs"
            if e in ESTIMATE_ONLY:
                return "estimate_only", f"{c.show(e)} computes no statistic"
            if not _null(res, "primary_statistic"):
                return "primary_statistic", "non_finite_no_fallback needs primary_statistic present and null"
            if f is not None and not _null(res, "fallback_statistic"):
                return "fallback_statistic", "the row has a fallback: run it, or show fallback_statistic present and null"
        return None
    if used not in c.allowed:
        return "not_the_choice", f"{json.dumps(used)} is not the choice ({', '.join(map(c.show, c.allowed))})"
    if f is not None and used == f and f != e:
        reason = res.get("fallback_reason")
        if reason not in FALLBACK:
            return "fallback_reason", f"the fallback ran without a fallback_reason in {', '.join(FALLBACK)}"
        if reason == "non_finite_statistic" and not _null(res, "primary_statistic"):
            return "primary_statistic", "fallback_reason non_finite_statistic needs primary_statistic present and null"
        totals = res.get("arm_totals")
        if reason == "zero_arm_total" and not (c.record.selected.get("effect_size") == "rate_ratio" and isinstance(totals, dict)
                                               and any(_number(v) and v == 0 for v in totals.values())):
            return "zero_arm_total", "fallback_reason zero_arm_total needs a rate_ratio row and a 0 in arm_totals"
    if c.record.tie and not c.open and used == e and e in NULL_VALUE_TESTS:
        expected = now.locked["null_value"] if now is not None and "null_value" in now.locked else null_value
        if expected is None:
            return "null_value_unstated", (f"{c.show(e)} tests against a null value the owner states at the plan gate "
                                           "(null_value is null)")
        if "null_value" not in res or jcs(res["null_value"]) != jcs(expected):
            return "null_value", "the null value run is not the plan's null_value"
    return None


@platform("stat.method_matches_choice")
async def method_matches_choice(inputs: PlatformInputs) -> CheckResult:
    record, path, _ = await platform_record(inputs, "choice")
    if path:
        raise CheckError("args.choice must be the record, not a path into it", "bad_args", argument="choice")
    now = overlaid(inputs)
    c = _choice(record, inputs.ctx.plan.preregistration, now)
    judged = []
    for name, entry in declared(inputs, "result.json"):
        if entry is not None and isinstance(res := await output_json(inputs, entry), dict) and "method_used" in res:
            judged.append((name, res))
    base: dict[str, Json] = {"rule_id": record.rule_id, "tie": record.tie, "expected": c.expected, "fallback": c.fallback,
                             "allowed": c.allowed}
    if not judged:
        return CheckResult(check_id="stat.method_matches_choice", status="fail",
                           message="no result.json output carries method_used", details={"rule": "no_method_used", **base},
                           citation=_CITATION)
    for name, res in judged:
        broken = _judge(c, res, inputs.args.get("null_value"), now)
        if broken is not None:
            details = {"rule": broken[0], "output": name, "method_used": res["method_used"], **base,
                       "found": {k: res[k] for k in _EVIDENCE if k in res}}
            return CheckResult(check_id="stat.method_matches_choice", status="fail", message=line(f"output {name}: {broken[1]}"),
                               details=details, citation=_CITATION)
    return CheckResult(check_id="stat.method_matches_choice", status="pass", message="the method run is the plan's",
                       citation=_CITATION)


# --- stat.prereg_followed (rulings 18 to 20) ----------------------------------------------------------------------------------


_ABSENT = object()
_OWNER_FACTS = frozenset({"rows_seen_before_lock"})            # never compared with a result (M4b Revision 30 item 4)


def _by_id(value: Any) -> dict[str, dict[str, Any]] | None:
    """A hypotheses list as {id: hypothesis} when every item is an object with a string id, ids unique; else None."""
    if not isinstance(value, list) or not all(isinstance(h, dict) and isinstance(h.get("id"), str) for h in value):
        return None
    out = {h["id"]: h for h in value}
    return out if len(out) == len(value) else None


def _diff(expected: dict[str, Any], found: dict[str, Any]) -> list[tuple[str, Any, Any]]:
    """(path, expected, found) for each path where `found` differs from `expected`, `_ABSENT` on the side that lacks it, in
    deviation_paths' grammar (a top-level key, `locked.<k>`, `hypotheses.<id>.<f>`), sorted by path."""
    out: list[tuple[str, Any, Any]] = []

    def compare(prefix: str, e: dict[str, Any], f: dict[str, Any]) -> None:
        for key in sorted(set(e) | set(f)):
            a, b = e.get(key, _ABSENT), f.get(key, _ABSENT)
            if a is _ABSENT or b is _ABSENT or jcs(a) != jcs(b):
                out.append((prefix + key, a, b))

    for key in sorted(set(expected) | set(found)):
        e, f = expected.get(key, _ABSENT), found.get(key, _ABSENT)
        if key == "locked" and isinstance(e, dict) and isinstance(f, dict):
            compare("locked.", e, f)
        elif key == "hypotheses" and _by_id(e) is not None and _by_id(f) is not None:
            ids, before = (_by_id(e), _by_id(f)), len(out)
            for hid in sorted(set(ids[0]) | set(ids[1])):
                if hid in ids[0] and hid in ids[1]:
                    compare(f"hypotheses.{hid}.", ids[0][hid], ids[1][hid])
                else:
                    out.append((f"hypotheses.{hid}", ids[0].get(hid, _ABSENT), ids[1].get(hid, _ABSENT)))
            if len(out) == before and jcs(e) != jcs(f):
                out.append(("hypotheses", e, f))                 # the same hypotheses in another order
        elif e is _ABSENT or f is _ABSENT or jcs(e) != jcs(f):
            out.append((key, e, f))
    return sorted(out, key=lambda d: d[0])


def _followed(status: str, message: str, **details: Json) -> CheckResult:
    return CheckResult(check_id="stat.prereg_followed", status=status, message=line(message), details=details)


def prereg_followed(prereg: Preregistration | None, deviations: Sequence[DeviationRef], results: Sequence[bytes | None], *,
                    names: Sequence[str] | None = None) -> CheckResult:
    """Ruling 18's pure entry point (see the module docstring)."""
    labels = list(names) if names is not None else [str(i) for i in range(1, len(results) + 1)]
    if prereg is None:
        return _followed("error", "the plan has no pre-registration", reason="no_preregistration")
    try:
        locked = overlay(prereg, deviations)
    except DeviationError as error:                               # its message never holds a proposed value
        return _followed("error", "an approved deviation cannot be applied", reason="deviation_error", error=str(error))
    unlocked = unlocked_paths(prereg) | _OWNER_FACTS
    expected = drop_paths(prereg_projection(locked), unlocked)
    members: list[tuple[str, Any]] = []
    for label, data in zip(labels, results, strict=True):
        if data is None:
            continue                                              # an optional result left unwritten counts as absent
        if len(data) > PROFILE_MAX_BYTES:
            return _followed("error", "checks_payload_too_large", reason="payload_too_large", output=label)
        try:
            value = strict_json(data)
        except (ValueError, RecursionError):
            return _followed("error", f"output {label}: not strict JSON", reason="not_strict_json", output=label)
        if isinstance(value, dict) and "prereg" in value:
            members.append((label, value["prereg"]))
    if not members:
        return _followed("fail", "no result.json output carries a prereg member", rule="no_member")
    differs: list[Json] = []
    missing: list[Json] = []
    extra: list[Json] = []
    first: tuple[str, list[str]] | None = None
    for label, member in members:
        found = drop_paths(member, unlocked) if isinstance(member, dict) else member
        if isinstance(found, dict) and jcs(found) == jcs(expected):
            continue
        rows = _diff(expected, found) if isinstance(found, dict) else [("prereg", expected, found)]
        shown = []
        for path, e, f in rows:
            if f is _ABSENT:
                missing.append({"output": label, "path": path, "expected": e})
                shown.append(f"{path} (missing)")
            elif e is _ABSENT:
                extra.append({"output": label, "path": path, "found": f})
                shown.append(f"{json.dumps(path)} (extra)")       # the path holds a key the cell wrote
            else:
                differs.append({"output": label, "path": path, "expected": e, "found": f})
                shown.append(path)
        first = first or (label, shown)
    if first is None:
        return _followed("pass", "every prereg member equals the pre-registration")
    details: dict[str, Json] = {"differs": differs, "missing": missing, "extra": extra}
    return _followed("fail", f"output {first[0]}: prereg differs from the pre-registration at {', '.join(first[1])}",
                     **{k: v for k, v in details.items() if v})


@platform("stat.prereg_followed")
async def prereg_followed_check(inputs: PlatformInputs) -> CheckResult:
    results = declared(inputs, "result.json")
    blobs = [None if entry is None else await inputs.ctx.blobs.get_bytes(entry.sha256) for _, entry in results]
    return prereg_followed(inputs.ctx.plan.preregistration, inputs.deviations, blobs, names=[name for name, _ in results])


# --- ruling 18: the script's DeviationRef builder ------------------------------------------------------------------------------


def deviation_refs(gates: Iterable[tuple[str, GatePayload, GateDecision | None]], *, run_id: str, step_id: str,
                   attempt: int) -> tuple[DeviationRef, ...]:
    """The checked attempt's approved deviations, in call order (see the module docstring)."""
    by_id = {gid: (payload, decision) for gid, payload, decision in gates}
    refs: list[DeviationRef] = []
    for seq in range(1, MAX_SEQ + 1):
        gid = gate_id(run_id, f"{step_id}:{attempt}:{seq}:deviation")
        payload, decision = by_id.get(gid, (None, None))
        if (decision is not None and decision.action == "approve" and _OWNER.fullmatch(decision.decided_by)
                and isinstance(payload.body, DeviationBody)):
            refs.append(DeviationRef(gate_id=gid, field=payload.body.field, decision="approved", proposed=payload.body.proposed))
    return tuple(refs)
