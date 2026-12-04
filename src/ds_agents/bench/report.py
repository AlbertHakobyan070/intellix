"""Bench reports and `run.json` (docs/contracts/M8.md section 7.10, with 7.3, 7.7, 7.8, 9.3; EVALUATION section 11).

Contract:
- `BenchRun` is `run.json` (`bench_run.v1.json`), 7.10's fields; a `test` or `all` split needs a `git_sha` (7.5).
- `load_results(path) -> ResultsFile` reads one results file (M5b 8.4: one `TaskResult` per line, then a summary line, any line
  without `components`, whose `suite` names the file's suite). Section 7.3's result fields (`EXTRA_KEYS`, with 7.3's defaults)
  are read beside M5-8's `TaskResult` into a `ResultRow`, so a file reads the same before and after M8-5b adds them to the
  model. Refused (`BenchSetupError`, exit 2): an unreadable file or line, a row that fails its model, not exactly one suite in
  the summary lines, a (task id, version, rep) twice, a `grounding` with `supported` > `resolved` or `resolved` > `citations`
  (EVALUATION section 9: a citation must resolve and support), an `unjudged` row whose `components.rubric` is not `fail`
  (7.7 item 4: unjudged is never passed) or whose `notes` name none of 9.3's reasons (`UNJUDGED_REASONS`, `judge_suspect`
  included, Revision 9 item 22.5) (`results_invalid`); a row with no `bench_run_id`, or a file with no row
  (`results_unidentified`: the seed of 7.8 needs every input's id), except a test-split run of a suite with no test task
  (22.7): its summary lines alone, each with `n` 0, a `bench_run_id` and no `setup_error`, read as a file of no rows with
  that id (the id in the file is what `ledger.check_opening` counts as the opening's run of that suite).
- `load_baselines(folder)` reads `<suite>.jsonl` (M8-D37); an empty folder gives `{}` (every suite `no_baseline`); a missing
  folder, or a file whose suite is not its stem, is `BenchSetupError("baseline_invalid")`. `budgets_of(tasks)` maps each task's
  `(id, version)` to `budget_max.usd`.
- `build_report(results, *, ledger_openings, baselines, budgets, agreement, agreement_unavailable, eta, b)`: one `SuiteReport`
  per input file (two files of one suite are refused), sorted by suite; the seed is `stats.seed_of` over every input file's
  ids (never the baselines'), so the report is the same in any file order. Per suite, over the rows not `skipped` (skipped
  rows are counted and named apart, 7.6):
  - n = tasks (`(id, version)`), `k` the highest rep; `pass_at_1` the bootstrap interval of the per-task pass@1 (tasks, not
    reps); `pass_at_3` the share of tasks with a success when every task has exactly 3 reps, else None;
  - `rubric_mean` over `judged` rows with a score; `unjudged` and its reasons apart;
  - `trap_recall` (suite `traps`): a trap is a hit when every one of its reps succeeded; k/n with `stats.wilson`;
  - `grounding` summed, an `unjudged` row's citations counted and none of them supported (8.1: unjudged counts as not
    supporting); `grounding_precision` = supported / citations (None without citations);
  - `cost_usd` the total of every row; `cost` and `latency` (median and IQR, `quantile7`) over warm rows only, `cold` counted
    beside; `budget_usd` = the sum of the counted rows' budgets when `budgets` holds every one, else None (the cost gate then
    fails for missing input);
  - against a baseline: `paired` (`stats.paired_delta` on per-task pass@1, its `se` and `noise_margin` = `NOISE_MULT` x se,
    M8-D44) and McNemar on `stats.mcnemar_basis(k_base, k_cand)`, `rep1` whenever a side's tasks do not all have that k (the
    majority is undefined then; rep1 is the task's first counted run); `baseline_latency_p50` from the baseline's warm rows;
    without one `no_baseline` (the one-sample `pass_at_1` stands);
  - `diag`: `n<10` below `DIAG_N` tasks, `no_baseline`, `judge_same_family` when any row's judge shares the writers' family.
  Report-wide: Holm over the paired suites' McNemar p; `improved_overall` exactly when a suite is Holm-rejected and its paired
  interval lies above 0; `agreement` per rubric dimension by `stats.agreement` (none with `agreement_unavailable`, which may
  not be given with pairs); 9.3's banners; `eta` (the bench population's coverage, measured by the caller, or None: printed as
  not measured); "test split opened N times".
- `render_markdown(report)` and `write_report(report, folder) -> (report.json, report.md)`: the JSON is the model dump
  (sorted keys, indent 2, ASCII, LF); the markdown prints every field, the paired `se` and `3.6 x se` and the McNemar basis.
"""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from ds_agents.bench import stats
from ds_agents.bench.models import BenchSetupError, BenchTask, Suite, TaskResult
from ds_agents.checks.models import JudgeIdentity
from ds_agents.plan.ir import Frozen, NonNegInt, PosInt, RunIdStr, UnitFloat

__all__ = ["BANNERS", "EXTRA_KEYS", "UNJUDGED_REASONS", "Banner", "BenchReport", "BenchRun", "BenchRunId", "EtaCoverage",
           "GitSha", "GroundingCount", "HolmEntry", "Paired", "Recall", "ResultRow", "ResultsFile", "Spread", "SuiteReport",
           "budgets_of", "build_report", "load_baselines", "load_results", "render_markdown", "write_report"]

BenchRunId = Annotated[str, Field(pattern=r"^bench_[0-9A-HJKMNP-TV-Z]{26}$")]
BENCH_RUN_ID = re.compile(r"bench_[0-9A-HJKMNP-TV-Z]{26}")
GitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Diag = Literal["n<10", "no_baseline", "judge_same_family"]

EXTRA_KEYS = ("bench_run_id", "rep", "split", "judged", "rubric_score", "judge", "same_family", "grounding", "cold", "skipped")
UNJUDGED_REASONS = ("judge_refused_policy", "judge_budget", "judge_unavailable", "judge_suspect")
BANNERS = {                                     # section 9.3's report banners
    "judge_same_family": "Judges share a model family with the writers: reviews are less independent",
    **{name: f"Some tasks were not judged ({name})" for name in UNJUDGED_REASONS},
    "judge_agreement_unavailable": "No second judge family: agreement was not measured",
    "bench_skipped_budget": "Some tasks were not run: the nightly bench budget was reached",
}


class GroundingCount(Frozen):
    citations: NonNegInt
    resolved: NonNegInt
    supported: NonNegInt

    @model_validator(mode="after")
    def _nested(self) -> GroundingCount:
        if not self.supported <= self.resolved <= self.citations:
            raise ValueError("grounding needs supported <= resolved <= citations")
        return self


class ResultRow(Frozen):
    """A results-file line: M5-8's `TaskResult` and section 7.3's fields (their defaults are 7.3's)."""

    result: TaskResult
    bench_run_id: BenchRunId | None = None
    rep: PosInt = 1
    split: Literal["dev", "test"] = "dev"
    judged: Literal["judged", "unjudged", "n/a"] = "n/a"
    rubric_score: UnitFloat | None = None
    judge: JudgeIdentity | None = None
    same_family: bool | None = None
    grounding: GroundingCount | None = None
    cold: bool = False
    skipped: Literal["budget", "setup"] | None = None

    @model_validator(mode="after")
    def _unjudged(self) -> ResultRow:
        if self.judged == "unjudged":
            if self.result.components.get("rubric") != "fail":
                raise ValueError("an unjudged row has components.rubric fail (section 7.7 item 4)")
            if not any(note in UNJUDGED_REASONS for note in self.result.notes):
                raise ValueError(f"an unjudged row names its reason in notes, one of {', '.join(UNJUDGED_REASONS)}")
        return self

    @property
    def key(self) -> stats.TaskKey:
        return self.result.id, self.result.version


class ResultsFile(Frozen):
    suite: Suite
    bench_run_ids: tuple[BenchRunId, ...]
    rows: tuple[ResultRow, ...]


class BenchRun(Frozen):
    bench_run_id: BenchRunId
    git_sha: GitSha | None
    suites: tuple[str, ...]
    split: Literal["dev", "test", "all"]
    mode: Literal["hermetic", "replay", "live"]
    k: PosInt
    seed: NonNegInt
    engines_profile: str | None
    judge_profile: str | None
    judge2_profile: str | None
    anchor_run_ids: tuple[RunIdStr, ...]
    started_at: AwareDatetime
    finished_at: AwareDatetime
    ledger_openings: NonNegInt

    @model_validator(mode="after")
    def _rules(self) -> BenchRun:
        if self.split != "dev" and self.git_sha is None:
            raise ValueError("a test or all split run records its git_sha (section 7.5)")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at precedes started_at")
        return self


class Spread(Frozen):
    n: PosInt
    median: float
    q1: float
    q3: float


class Recall(Frozen):
    k: NonNegInt
    n: NonNegInt
    lo: float
    hi: float


class Paired(Frozen):
    baseline_run_ids: tuple[BenchRunId, ...]
    delta: stats.PairedDelta
    se: float | None                                    # the bootstrap se of the mean difference (M8-D44)
    noise_margin: float | None                          # NOISE_MULT x se
    mcnemar_basis: Literal["majority", "rep1"]
    mcnemar_b: NonNegInt                                # base success, candidate failure
    mcnemar_c: NonNegInt                                # base failure, candidate success
    mcnemar_p: float
    k_base: NonNegInt
    k_cand: NonNegInt


class SuiteReport(Frozen):
    suite: Suite
    splits: tuple[Literal["dev", "test"], ...]
    n: NonNegInt
    rows: NonNegInt
    k: NonNegInt
    pass_at_1: stats.Interval | None
    pass_at_3: float | None
    rubric_mean: float | None
    judged: NonNegInt
    unjudged: NonNegInt
    unjudged_reasons: dict[str, NonNegInt]
    skipped_budget: NonNegInt
    skipped_setup: NonNegInt
    skipped_tasks: tuple[str, ...]
    trap_recall: Recall | None
    grounding: GroundingCount | None
    grounding_precision: float | None
    cost_usd: float
    budget_usd: float | None
    cost: Spread | None
    latency: Spread | None
    cold: NonNegInt
    baseline_latency_p50: float | None
    same_family: bool
    no_baseline: bool
    diag: tuple[Diag, ...]
    paired: Paired | None


class HolmEntry(Frozen):
    p_adj: float
    reject: bool


class Banner(Frozen):
    name: str
    text: str


class EtaCoverage(Frozen):
    n: NonNegInt
    coverage_80: UnitFloat | None


class BenchReport(Frozen):
    bench_run_ids: tuple[BenchRunId, ...]
    seed: NonNegInt
    b: PosInt
    suites: tuple[SuiteReport, ...]
    holm: dict[str, HolmEntry]
    improved_overall: bool
    agreement: dict[str, stats.AgreementVerdict]
    agreement_unavailable: bool
    eta: EtaCoverage | None
    banners: tuple[Banner, ...]
    ledger_openings: NonNegInt

    def suite(self, name: str) -> SuiteReport | None:
        return next((s for s in self.suites if s.suite == name), None)


# --- reading ---------------------------------------------------------------------------------------------------------------


def _first(error: ValidationError) -> str:
    first = error.errors()[0]
    return f"{'.'.join(str(p) for p in first['loc']) or 'row'}: {first['msg']}"


def load_results(path: Path) -> ResultsFile:
    name = Path(path).name

    def refuse(code: str, message: str) -> BenchSetupError:
        return BenchSetupError(code, f"{name}: {message}")

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise refuse("results_invalid", f"cannot be read: {type(error).__name__}") from None
    rows: list[ResultRow] = []
    suites: set[Any] = set()
    summaries: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            raise refuse("results_invalid", f"line {number} is not JSON") from None
        if not isinstance(data, dict):
            raise refuse("results_invalid", f"line {number} is not an object")
        if "components" not in data:
            suites.add(data.get("suite"))
            summaries.append(data)
            continue
        extras = {k: data.pop(k) for k in EXTRA_KEYS if k in data}
        try:
            rows.append(ResultRow(result=TaskResult.model_validate(data), **extras))
        except ValidationError as error:
            raise refuse("results_invalid", f"line {number}: {_first(error)}") from None
    if len(suites) != 1:
        raise refuse("results_invalid", f"its summary lines name {len(suites)} suites, not one")
    keys = Counter((r.result.id, r.result.version, r.rep) for r in rows)
    twice = sorted(f"{i} v{v} rep {rep}" for (i, v, rep), count in keys.items() if count > 1)
    if twice:
        raise refuse("results_invalid", f"{', '.join(twice)} appear twice")
    ids = {r.bench_run_id for r in rows}
    if not rows and all(s.get("n") == 0 and "setup_error" not in s for s in summaries):
        ids = {s.get("bench_run_id") for s in summaries}         # a test split with no task: n 0 (22.7)
        if len(ids) != 1 or not isinstance(next(iter(ids)), str) or BENCH_RUN_ID.fullmatch(next(iter(ids))) is None:
            raise refuse("results_unidentified", "a results file of n 0 names its one bench_run_id in its summary")
    elif not rows or None in ids:
        raise refuse("results_unidentified", "every row needs its bench_run_id (the report's seed, section 7.8)")
    try:
        return ResultsFile(suite=suites.pop(), bench_run_ids=tuple(sorted(ids)), rows=tuple(rows))
    except ValidationError as error:
        raise refuse("results_invalid", _first(error)) from None


def load_baselines(folder: Path) -> dict[str, ResultsFile]:
    folder = Path(folder)
    if not folder.is_dir():
        raise BenchSetupError("baseline_invalid", f"{folder.name}: the baselines folder is missing")
    out: dict[str, ResultsFile] = {}
    for path in sorted(folder.glob("*.jsonl")):
        loaded = load_results(path)
        if loaded.suite != path.stem:
            raise BenchSetupError("baseline_invalid", f"{path.name} holds suite {loaded.suite}, not {path.stem}")
        out[path.stem] = loaded
    return out


def budgets_of(tasks: Iterable[BenchTask]) -> dict[stats.TaskKey, float]:
    return {(t.id, t.version): t.budget_max.usd for t in tasks}


# --- building --------------------------------------------------------------------------------------------------------------


def _runs(rows: Sequence[ResultRow]) -> dict[stats.TaskKey, tuple[bool, ...]]:
    grouped: dict[stats.TaskKey, list[tuple[int, bool]]] = defaultdict(list)
    for r in rows:
        grouped[r.key].append((r.rep, r.result.success))
    return {k: tuple(ok for _, ok in sorted(v)) for k, v in grouped.items()}


def _spread(xs: Sequence[float]) -> Spread | None:
    if not xs:
        return None
    return Spread(n=len(xs), median=stats.quantile7(xs, 0.5), q1=stats.quantile7(xs, 0.25), q3=stats.quantile7(xs, 0.75))


def _k(runs: Mapping[stats.TaskKey, tuple[bool, ...]]) -> tuple[int, bool]:
    """The side's highest rep count and whether every task has it."""
    counts = {len(v) for v in runs.values()}
    return max(counts, default=0), len(counts) <= 1


def _paired(base: ResultsFile, runs: Mapping[stats.TaskKey, tuple[bool, ...]], *, seed: int, b: int) -> Paired:
    base_runs = _runs([r for r in base.rows if r.skipped is None])
    delta = stats.paired_delta({k: stats.pass_at_1(v) for k, v in base_runs.items()},
                               {k: stats.pass_at_1(v) for k, v in runs.items()}, b=b, seed=seed)
    (k_base, base_even), (k_cand, cand_even) = _k(base_runs), _k(runs)
    basis = stats.mcnemar_basis(k_base, k_cand) if base_even and cand_even else "rep1"
    mb, mc = stats.discordant(base_runs, runs, basis)
    se = delta.interval.se if delta.interval is not None else None
    return Paired(baseline_run_ids=base.bench_run_ids, delta=delta, se=se,
                  noise_margin=None if se is None else stats.NOISE_MULT * se, mcnemar_basis=basis, mcnemar_b=mb, mcnemar_c=mc,
                  mcnemar_p=stats.mcnemar_exact(mb, mc), k_base=k_base, k_cand=k_cand)


def _suite(f: ResultsFile, base: ResultsFile | None, budgets: Mapping[stats.TaskKey, float] | None, *, seed: int,
           b: int) -> SuiteReport:
    counted = [r for r in f.rows if r.skipped is None]
    skipped = [r for r in f.rows if r.skipped is not None]
    runs = _runs(counted)
    p1 = {k: stats.pass_at_1(v) for k, v in runs.items()}
    n = len(runs)
    judged = [r for r in counted if r.judged == "judged" and r.rubric_score is not None]
    unjudged = [r for r in counted if r.judged == "unjudged"]
    reasons = Counter(next(note for note in r.result.notes if note in UNJUDGED_REASONS) for r in unjudged)
    trap = None
    if f.suite == "traps":
        hits = sum(all(v) for v in runs.values())
        lo, hi = stats.wilson(hits, n)
        trap = Recall(k=hits, n=n, lo=lo, hi=hi)
    marks = [(r.grounding, r.judged != "unjudged") for r in counted if r.grounding is not None]
    grounding = GroundingCount(citations=sum(g.citations for g, _ in marks), resolved=sum(g.resolved for g, _ in marks),
                               supported=sum(g.supported for g, judged in marks if judged)) if marks else None
    warm = [r for r in counted if not r.cold]
    budget = None
    if budgets is not None and all(r.key in budgets for r in counted):
        budget = sum(budgets[r.key] for r in counted)
    paired = _paired(base, runs, seed=seed, b=b) if base is not None else None
    base_warm = [r.result.wall_s for r in base.rows if r.skipped is None and not r.cold] if base is not None else []
    same_family = any(r.same_family for r in f.rows)
    diag: list[Diag] = []
    if n < stats.DIAG_N:
        diag.append("n<10")
    if base is None:
        diag.append("no_baseline")
    if same_family:
        diag.append("judge_same_family")
    return SuiteReport(
        suite=f.suite, splits=tuple(sorted({r.split for r in counted})), n=n, rows=len(counted),
        k=max((r.rep for r in counted), default=0),
        pass_at_1=stats.bootstrap_ci(p1, b=b, seed=seed) if p1 else None,
        pass_at_3=sum(any(v) for v in runs.values()) / n if n and all(len(v) == 3 for v in runs.values()) else None,
        rubric_mean=statistics.fmean(r.rubric_score for r in judged) if judged else None, judged=len(judged),
        unjudged=len(unjudged), unjudged_reasons=dict(sorted(reasons.items())),
        skipped_budget=sum(r.skipped == "budget" for r in skipped), skipped_setup=sum(r.skipped == "setup" for r in skipped),
        skipped_tasks=tuple(sorted({r.result.id for r in skipped})), trap_recall=trap, grounding=grounding,
        grounding_precision=grounding.supported / grounding.citations if grounding and grounding.citations else None,
        cost_usd=sum(r.result.cost_usd for r in f.rows), budget_usd=budget,
        cost=_spread([r.result.cost_usd for r in warm]), latency=_spread([r.result.wall_s for r in warm]),
        cold=len(counted) - len(warm), baseline_latency_p50=stats.quantile7(base_warm, 0.5) if base_warm else None,
        same_family=same_family, no_baseline=base is None, diag=tuple(diag), paired=paired)


def build_report(results: Sequence[ResultsFile], *, ledger_openings: int, baselines: Mapping[str, ResultsFile] | None = None,
                 budgets: Mapping[stats.TaskKey, float] | None = None,
                 agreement: Mapping[str, tuple[Sequence[float], Sequence[float]]] | None = None,
                 agreement_unavailable: bool = False, eta: EtaCoverage | None = None, b: int = stats.B) -> BenchReport:
    if not results:
        raise BenchSetupError("results_invalid", "a report needs at least one results file")
    if agreement and agreement_unavailable:
        raise ValueError("agreement pairs and agreement_unavailable exclude each other")
    by_suite: dict[str, ResultsFile] = {}
    for f in results:
        if f.suite in by_suite:
            raise BenchSetupError("results_invalid", f"two results files for suite {f.suite}: report them apart")
        by_suite[f.suite] = f
    ids = sorted({i for f in results for i in f.bench_run_ids})
    seed = stats.seed_of(ids)
    suites = tuple(_suite(f, (baselines or {}).get(name), budgets, seed=seed, b=b) for name, f in sorted(by_suite.items()))
    paired = {s.suite: s.paired for s in suites if s.paired is not None and s.paired.delta.interval is not None}
    holm = stats.holm({name: p.mcnemar_p for name, p in paired.items()})
    improved = any(reject and paired[name].delta.interval.lo > 0 for name, (_, reject) in holm.items())
    banners = []
    if any(s.same_family for s in suites):
        banners.append("judge_same_family")
    banners += sorted({reason for s in suites for reason in s.unjudged_reasons})
    if agreement_unavailable:
        banners.append("judge_agreement_unavailable")
    if any(s.skipped_budget for s in suites):
        banners.append("bench_skipped_budget")
    return BenchReport(
        bench_run_ids=tuple(ids), seed=seed, b=b, suites=suites,
        holm={name: HolmEntry(p_adj=p, reject=reject) for name, (p, reject) in sorted(holm.items())}, improved_overall=improved,
        agreement={dim: stats.agreement(r1, r2) for dim, (r1, r2) in sorted((agreement or {}).items())},
        agreement_unavailable=agreement_unavailable, eta=eta, banners=tuple(Banner(name=n, text=BANNERS[n]) for n in banners),
        ledger_openings=ledger_openings)


# --- writing ---------------------------------------------------------------------------------------------------------------


def _f(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def _suite_lines(s: SuiteReport) -> list[str]:
    out = [f"## {s.suite}", "", f"- n {s.n} tasks ({s.rows} rows, k {s.k}; split {', '.join(s.splits) or 'none'})"
           + (f"; diag: {', '.join(s.diag)}" if s.diag else "")]
    if s.pass_at_1 is not None:
        iv = s.pass_at_1
        out.append(f"- pass@1 {iv.mean:.3f} [{iv.lo:.3f}, {iv.hi:.3f}] ({iv.level:.0%} bootstrap, B {iv.b})")
    if s.pass_at_3 is not None:
        out.append(f"- pass@3 {s.pass_at_3:.3f}")
    out.append(f"- rubric mean {_f(s.rubric_mean)}; judged {s.judged}, unjudged {s.unjudged}"
               + "".join(f", {name} {count}" for name, count in s.unjudged_reasons.items()))
    if s.skipped_budget or s.skipped_setup:
        out.append(f"- not run: budget {s.skipped_budget}, setup {s.skipped_setup} ({', '.join(s.skipped_tasks)})")
    if s.trap_recall is not None:
        t = s.trap_recall
        out.append(f"- trap recall {t.k}/{t.n}, Wilson 95 % [{t.lo:.4f}, {t.hi:.4f}]")
    if s.grounding is not None:
        g = s.grounding
        out.append(f"- grounding precision {_f(s.grounding_precision)} ({g.supported} supported, {g.resolved} resolved of "
                   f"{g.citations} citations)")
    cost, lat = s.cost, s.latency
    out.append(f"- cost {s.cost_usd:.4f} USD (budget {_f(s.budget_usd, 4)}); per row median {_f(cost and cost.median, 4)}, "
               f"IQR {_f(cost and cost.q1, 4)}-{_f(cost and cost.q3, 4)}")
    out.append(f"- latency median {_f(lat and lat.median, 1)} s, IQR {_f(lat and lat.q1, 1)}-{_f(lat and lat.q3, 1)} s; "
               f"cold rows {s.cold} (counted beside); baseline p50 {_f(s.baseline_latency_p50, 1)} s")
    p = s.paired
    if p is None:
        out.append("- no baseline (no_baseline): the one-sample pass@1 interval above stands")
    else:
        d = p.delta
        line = f"- paired vs baseline ({', '.join(p.baseline_run_ids)}): {d.n} tasks"
        if d.interval is not None:
            iv = d.interval
            line += f", delta {iv.mean:+.3f} [{iv.lo:+.3f}, {iv.hi:+.3f}], se {p.se:.4f}, 3.6 × se {p.noise_margin:.4f}"
        line += (f"; McNemar p {p.mcnemar_p:.4g} (McNemar basis {p.mcnemar_basis}, b {p.mcnemar_b}, c {p.mcnemar_c}, "
                 f"k {p.k_base} vs {p.k_cand}); baseline only {len(d.base_only)}, candidate only {len(d.cand_only)}")
        out.append(line)
    return [*out, ""]


def render_markdown(report: BenchReport) -> str:
    out = ["# Bench report", "", f"test split opened {report.ledger_openings} times", "",
           f"bench runs {', '.join(report.bench_run_ids)}; seed {report.seed}, B {report.b}", ""]
    if report.banners:
        out += ["## Banners", "", *(f"- {b.text}" for b in report.banners), ""]
    for s in report.suites:
        out += _suite_lines(s)
    if report.holm:
        out += ["## Holm across suites", "", *(f"- {name}: adjusted p {h.p_adj:.4g}, {'rejected' if h.reject else 'kept'}"
                                               for name, h in report.holm.items()),
                f"- improved overall: {'yes' if report.improved_overall else 'no'}", ""]
    out += ["## Judge agreement", ""]
    if report.agreement_unavailable:
        out.append("- judge_agreement_unavailable")
    elif not report.agreement:
        out.append("- no agreement sample")
    for dim, v in report.agreement.items():
        a = v.agreement
        nums = "" if a is None else f": kappa {_f(a.kappa)}, p_o {a.p_o:.4f}, AC1 {a.ac1:.4f}, n {a.n}"
        out.append(f"- {dim} {v.verdict if v.verdict == 'measured' else f'diag({v.verdict})'}{nums}")
    out.append("")
    if report.eta is None or report.eta.coverage_80 is None:
        out.append("ETA coverage: not measured")
    else:
        out.append(f"ETA coverage@80 {report.eta.coverage_80:.3f} (n {report.eta.n})")
    return "\n".join(out) + "\n"


def write_report(report: BenchReport, folder: Path) -> tuple[Path, Path]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    js, md = folder / "report.json", folder / "report.md"
    text = json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    js.write_bytes(text.encode("ascii"))
    with open(md, "w", encoding="utf-8", newline="\n") as f:
        f.write(render_markdown(report))
    return js, md
