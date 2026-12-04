"""The gate model (docs/contracts/M8.md section 8.1, with 21.2's `not_run`; EVALUATION section 9).

Contract:
- `GatesSpec` is `bench/gates.yaml` (`bench_gates.v1.json`): one field per gate of 8.1's table, in its order (`GATE_IDS`), each
  with its layers, runs, suites and thresholds, plus `diag_n`. tests/bench/test_gates_spec.py compares it with the table; a
  change is a contract revision. `load_gates(path)` refuses an unreadable or invalid file (`BenchSetupError("gates_invalid")`).
- `GateResult{gate, suite, dimension, status, reason, numbers}`: `status` is `pass`, `fail`, `diag` or `not_run`. `diag` and
  `not_run` name a reason (`DIAG_REASONS`: 8.1 and 9.3's statistical reasons; `NOT_RUN_REASONS`: 21.2's `pg_unavailable`, a
  separate status, never a `diag`); a pass carries none; a fail may (`missing_input`, `n<10`, `over_budget`, `latency`).
  `GateReport{layer, git_sha, results}` is `ci_gates.py`'s and `dsa bench gate`'s output.
- `exit_code(report, *, allow_not_run=())`: 1 when any gate fails, when a `not_run` gate is not in `allow_not_run` (21.2: only
  `--without pg` allows `replay_goldens`), or when no gate of the report ran (none, or every one `not_run`: nothing gated is
  not a pass); else 0 (`diag` never blocks).
- The gate rules (Revision 9 item 22.3): a `diag` gate never blocks, except `trap_recall`, where n < `min_n` fails
  (`trap_recall_gate`). The diag reasons apply by gate: the `SuiteReport`'s `n<10` to every live gate; `judge_same_family`
  only to the judged gates, `suite_success` and `grounding_precision`; `cost` and `trap_recall` are never `diag` for a judge
  reason. Otherwise missing input fails (`missing_input`).
  `suite_success_gate(delta, …)`: no baseline (None) is `diag(no_baseline)`, fewer than `diag_n` paired tasks `diag(n<10)`,
  else pass exactly when the paired lower bound > `lower_bound_above`; its numbers carry `se` and `noise_margin` (M8-D44). An
  interval at another level than the spec's `level` is `BenchSetupError("gates_invalid")`.
  `cost`: the suite cost over `max_cost_mult` x the budget fails; then latency: no baseline p50 is `diag(no_baseline)`, a p50
  over `max_p50_latency_mult` x the baseline's fails. `grounding_precision`: precision >= `min_precision`.
  `judge_agreement_gates(report, …)`: `diag(judge_agreement_unavailable)` when no second judge family was available, a
  `missing_input` fail when the report holds no sample, else one result per dimension: `small_sample` and `prevalence` are
  `diag`, a measured kappa passes at >= `min_kappa`. `eta_gate(coverage_80, n, …)`: `diag(n<200)` below `min_n`, a missing
  coverage fails, else pass inside `coverage_80`.
- `apply_live(report, spec, *, run, expected)` applies every gate whose `runs` hold `run` and whose `layers` hold `live` to each
  suite of `expected` that the gate names (22.2: `expected` is the suites this run should have produced, the manifests whose
  cadence is `run` and that gate, `suites.load_manifests`; so `suite_success`, `grounding_precision` and `cost`, which run on
  `nightly` and `weekly`, gate each suite on its own cadence); an expected suite the report does not hold is
  `fail(missing_input)` for each
  such gate (8.1: a gate never passes for want of data). A `run` that selects no live gate is `BenchSetupError("gates_invalid")`
  (nothing would be gated); `expected` given as one string is a `TypeError`. `layer` of the result is `live`.
  `live_pairs(spec, *, run, expected)` is the (gate, suite) pairs that selection gates, `judge_agreement` aside (its results
  carry no suite): `ledger.release_check` refuses a nightly or weekly verdict that lacks one (22.2).
"""
from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path
from typing import Literal, get_args

from pydantic import Field, ValidationError, model_validator

from ds_agents.bench import stats
from ds_agents.bench.models import BenchSetupError, read_yaml
from ds_agents.bench.report import BenchReport, GitSha, SuiteReport
from ds_agents.plan.ir import Frozen, OpenUnitFloat, PosInt, UnitFloat

__all__ = ["DIAG_REASONS", "GATE_IDS", "NOT_RUN_REASONS", "GateId", "GateReport", "GateResult", "GatesSpec", "apply_live",
           "eta_gate", "exit_code", "judge_agreement_gates", "live_pairs", "load_gates", "suite_success_gate", "trap_recall_gate"]

GateId = Literal["cookbook_goldens", "plan_determinism", "replay_goldens", "security_injection", "trap_recall", "suite_success",
                 "grounding_precision", "cost", "eta_calibration", "judge_agreement"]
GATE_IDS: tuple[str, ...] = get_args(GateId)
Layer = Literal["hermetic", "live", "ops"]
Run = Literal["pr", "push", "nightly", "weekly", "release"]
Status = Literal["pass", "fail", "diag", "not_run"]
DIAG_REASONS = frozenset({"n<10", "n<200", "no_baseline", "judge_same_family", "judge_agreement_unavailable", "prevalence",
                          "small_sample", "m5_8_not_merged"})
NOT_RUN_REASONS = frozenset({"pg_unavailable"})


class _Gate(Frozen):
    layers: tuple[Layer, ...]
    runs: tuple[Run, ...]
    suites: tuple[str, ...] = ()
    needs_pg: bool = False


class ShareGate(_Gate):
    min_share: UnitFloat


class DeterminismGate(ShareGate):
    compiles: PosInt
    hash_seeds: tuple[int, ...]


class FilesGate(_Gate):
    files: tuple[str, ...]


class TrapGate(_Gate):
    min_recall: UnitFloat
    min_n: PosInt


class SuccessGate(_Gate):
    lower_bound_above: float
    level: OpenUnitFloat


class GroundingGate(_Gate):
    min_precision: UnitFloat


class CostGate(_Gate):
    max_cost_mult: float = Field(gt=0)
    max_p50_latency_mult: float = Field(gt=0)


class EtaGate(_Gate):
    source: Literal["v_eta_recent"]
    window: PosInt
    min_n: PosInt
    coverage_80: tuple[UnitFloat, UnitFloat]


class AgreementGate(_Gate):
    min_kappa: float
    min_items: PosInt
    prevalence_pe: UnitFloat


class GatesSpec(Frozen):
    version: Literal[1]
    diag_n: PosInt
    cookbook_goldens: ShareGate
    plan_determinism: DeterminismGate
    replay_goldens: ShareGate
    security_injection: FilesGate
    trap_recall: TrapGate
    suite_success: SuccessGate
    grounding_precision: GroundingGate
    cost: CostGate
    eta_calibration: EtaGate
    judge_agreement: AgreementGate


class GateResult(Frozen):
    gate: GateId
    suite: str | None = None
    dimension: str | None = None
    status: Status
    reason: str | None = None
    numbers: dict[str, float | int | None] = {}

    @model_validator(mode="after")
    def _reason(self) -> GateResult:
        allowed = {"diag": DIAG_REASONS, "not_run": NOT_RUN_REASONS}.get(self.status)
        if allowed is not None:
            if self.reason is None:
                raise ValueError(f"a {self.status} result names its reason")
            if self.reason not in allowed:
                raise ValueError(f"{self.reason!r} is not a {self.status} reason ({', '.join(sorted(allowed))})")
        elif self.status == "pass" and self.reason is not None:
            raise ValueError("a pass carries no reason")
        return self


class GateReport(Frozen):
    layer: Layer
    git_sha: GitSha | None = None
    results: tuple[GateResult, ...]


def load_gates(path: Path) -> GatesSpec:
    try:
        return GatesSpec.model_validate(read_yaml(path))
    except BenchSetupError as error:
        raise BenchSetupError("gates_invalid", error.message) from None
    except ValidationError as error:
        first = error.errors()[0]
        raise BenchSetupError("gates_invalid", f"{Path(path).name}: {'.'.join(str(p) for p in first['loc'])}: "
                                               f"{first['msg']}") from None


def exit_code(report: GateReport, *, allow_not_run: Collection[str] = ()) -> int:
    if all(r.status == "not_run" for r in report.results):
        return 1
    blocked = any(r.status == "fail" or (r.status == "not_run" and r.gate not in allow_not_run) for r in report.results)
    return 1 if blocked else 0


# --- the gate rules --------------------------------------------------------------------------------------------------------


def _suite_diag(s: SuiteReport) -> str | None:
    return next((d for d in ("n<10", "judge_same_family") if d in s.diag), None)


def _r(gate: str, status: Status, reason: str | None = None, *, suite: str | None = None, dimension: str | None = None,
       **numbers: float | int | None) -> GateResult:
    return GateResult(gate=gate, suite=suite, dimension=dimension, status=status, reason=reason, numbers=numbers)


def trap_recall_gate(k: int, n: int, spec: GatesSpec, *, suite: str = "traps") -> GateResult:
    t = spec.trap_recall
    if n < t.min_n:
        return _r("trap_recall", "fail", f"n<{t.min_n}", suite=suite, k=k, n=n)
    return _r("trap_recall", "pass" if k / n >= t.min_recall else "fail", suite=suite, k=k, n=n)


def suite_success_gate(delta: stats.PairedDelta | None, spec: GatesSpec, *, suite: str, diag: str | None = None) -> GateResult:
    if diag is not None:
        return _r("suite_success", "diag", diag, suite=suite)
    if delta is None:
        return _r("suite_success", "diag", "no_baseline", suite=suite)
    if delta.n < spec.diag_n or delta.interval is None:
        return _r("suite_success", "diag", f"n<{spec.diag_n}", suite=suite, n=delta.n)
    iv = delta.interval
    if iv.level != spec.suite_success.level:
        raise BenchSetupError("gates_invalid", f"suite_success needs a {spec.suite_success.level} interval, not {iv.level}")
    ok = iv.lo > spec.suite_success.lower_bound_above
    return _r("suite_success", "pass" if ok else "fail", suite=suite, n=delta.n, mean=iv.mean, lo=iv.lo, hi=iv.hi, se=iv.se,
              noise_margin=stats.NOISE_MULT * iv.se)


def _trap(s: SuiteReport, spec: GatesSpec) -> GateResult:
    if s.trap_recall is None:
        return _r("trap_recall", "fail", "missing_input", suite=s.suite)
    return trap_recall_gate(s.trap_recall.k, s.trap_recall.n, spec, suite=s.suite)


def _success(s: SuiteReport, spec: GatesSpec) -> GateResult:
    return suite_success_gate(s.paired.delta if s.paired else None, spec, suite=s.suite, diag=_suite_diag(s))


def _grounding(s: SuiteReport, spec: GatesSpec) -> GateResult:
    if (d := _suite_diag(s)) is not None:
        return _r("grounding_precision", "diag", d, suite=s.suite)
    if s.grounding_precision is None:
        return _r("grounding_precision", "fail", "missing_input", suite=s.suite)
    ok = s.grounding_precision >= spec.grounding_precision.min_precision
    return _r("grounding_precision", "pass" if ok else "fail", suite=s.suite, precision=s.grounding_precision)


def _cost(s: SuiteReport, spec: GatesSpec) -> GateResult:
    c = spec.cost
    if "n<10" in s.diag:                                    # never a judge reason: cost does not depend on the judge (22.3)
        return _r("cost", "diag", "n<10", suite=s.suite)
    if s.budget_usd is None or s.latency is None:
        return _r("cost", "fail", "missing_input", suite=s.suite)
    nums = {"cost_usd": s.cost_usd, "budget_usd": s.budget_usd, "p50_s": s.latency.median,
            "baseline_p50_s": s.baseline_latency_p50}
    if s.cost_usd > c.max_cost_mult * s.budget_usd:
        return _r("cost", "fail", "over_budget", suite=s.suite, **nums)
    if s.baseline_latency_p50 is None:
        return _r("cost", "diag", "no_baseline", suite=s.suite, **nums)
    if s.latency.median > c.max_p50_latency_mult * s.baseline_latency_p50:
        return _r("cost", "fail", "latency", suite=s.suite, **nums)
    return _r("cost", "pass", suite=s.suite, **nums)


def judge_agreement_gates(report: BenchReport, spec: GatesSpec) -> tuple[GateResult, ...]:
    if report.agreement_unavailable:
        return (_r("judge_agreement", "diag", "judge_agreement_unavailable"),)
    if not report.agreement:
        return (_r("judge_agreement", "fail", "missing_input"),)
    out = []
    for dim, v in report.agreement.items():
        a = v.agreement
        nums = {} if a is None else {"n": a.n, "p_o": a.p_o, "p_e": a.p_e, "kappa": a.kappa, "ac1": a.ac1}
        if v.verdict != "measured":
            out.append(_r("judge_agreement", "diag", v.verdict, dimension=dim, **nums))
        else:
            ok = a is not None and a.kappa is not None and a.kappa >= spec.judge_agreement.min_kappa
            out.append(_r("judge_agreement", "pass" if ok else "fail", dimension=dim, **nums))
    return tuple(out)


def eta_gate(coverage_80: float | None, n: int, spec: GatesSpec) -> GateResult:
    e = spec.eta_calibration
    if n < e.min_n:
        return _r("eta_calibration", "diag", f"n<{e.min_n}", suite="ops", n=n, coverage_80=coverage_80)
    if coverage_80 is None:
        return _r("eta_calibration", "fail", "missing_input", suite="ops", n=n)
    lo, hi = e.coverage_80
    return _r("eta_calibration", "pass" if lo <= coverage_80 <= hi else "fail", suite="ops", n=n, coverage_80=coverage_80)


_LIVE: dict[str, Callable[[SuiteReport, GatesSpec], GateResult]] = {
    "trap_recall": _trap, "suite_success": _success, "grounding_precision": _grounding, "cost": _cost}


def live_pairs(spec: GatesSpec, *, run: str, expected: Collection[str]) -> frozenset[tuple[str, str]]:
    if isinstance(expected, str):
        raise TypeError("expected is a collection of suite names, not one string")
    return frozenset((g, s) for g in GATE_IDS if g != "judge_agreement" and run in getattr(spec, g).runs
                     and "live" in getattr(spec, g).layers for s in set(getattr(spec, g).suites) & set(expected))


def apply_live(report: BenchReport, spec: GatesSpec, *, run: Literal["nightly", "weekly", "release"] = "nightly",
               expected: Collection[str]) -> GateReport:
    if isinstance(expected, str):
        raise TypeError("expected is a collection of suite names, not one string")
    selected = [g for g in GATE_IDS if run in getattr(spec, g).runs and "live" in getattr(spec, g).layers]
    if not selected:
        raise BenchSetupError("gates_invalid", f"no live gate runs on the {run} run")
    pairs = live_pairs(spec, run=run, expected=expected)
    results: list[GateResult] = []
    for gate_id in selected:
        if gate_id == "judge_agreement":
            results += judge_agreement_gates(report, spec)
            continue
        for name in sorted(s for g, s in pairs if g == gate_id):
            s = report.suite(name)
            results.append(_LIVE[gate_id](s, spec) if s is not None else _r(gate_id, "fail", "missing_input", suite=name))
    return GateReport(layer="live", results=tuple(results))
