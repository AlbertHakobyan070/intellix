"""The sealed test split's ledger and the release rule (docs/contracts/M8.md 7.5, 8.3, 9.3; 21.2 item 3; EVALUATION section 8).

Contract:
- `LedgerEntry` is 7.5's model (`bench_ledger_entry.v1.json`), one per line of the repository's `bench/test_ledger.jsonl`
  (`ledger_path(root)`, `root` = `suites.bench_root()`), written as RFC 8785 canonical JSON and an LF. Beyond 7.5's field
  types: a `deviation` is the owner's (`who: owner`). `read_ledger(path)` refuses a missing file (`ledger_missing`), a line
  that does not validate or a `bench_run_id` used twice (`ledger_invalid`); an empty file is `()`. The file is never edited:
  8.2's check (M8-6) fails a change whose ledger is not its base's plus appended lines.
- `unseal(repo, *, suites, reason, who, deviation=None, clock)` (host only, M8-D43) refuses, writing nothing and before the
  clock is read (`BenchSetupError`, exit 2): a `reason` not 10 to 300 characters (`reason_invalid`); a `who` other than
  `owner` or `lead` (`who_invalid`, a role, never a name); no suite, a repeated suite or one that is not a bench suite
  (`suite_unknown`); a `deviation` not 10 to 300 characters, or one on a sha with no opening yet (`deviation_invalid`: it is
  set only on a later opening); a checkout where `git status --porcelain --untracked-files=all` lists anything at all,
  run with `--no-optional-locks` so that the check itself writes nothing (`checkout_dirty`); no git, no checkout or no HEAD
  (`git_unavailable`); a `reason` or `deviation` that `redact.scrub_text` would change (`reason_invalid`,
  `deviation_invalid`: the ledger is committed and never edited, so a secret is refused, never scrubbed); a non-empty ledger
  whose last byte is not an LF (`ledger_invalid`: the new line would join it); a ledger that already holds an opening of
  HEAD's code when the command lacks `--deviation` or `--who owner` (`reopened_sha`). HEAD's code is HEAD's sha and every
  line's sha in `same_code(repo, HEAD, ...)`: 7.5 commits each line before the next unseal, and that commit differs from the
  opened sha only in the ledger. Otherwise it reads the database clock (`clock()`, the caller's `SELECT now()`), appends one
  line with `git_sha` = HEAD and a new `bench_<ULID>` (`BENCH_RUN_ID`), flushes and `fsync`s it, and returns the entry: the
  line is on disk before any call the opening permits.
- `same_code(repo, sha, shas) -> frozenset` are the `shas` other than `sha` whose tree equals `sha`'s outside
  `bench/test_ledger.jsonl` (`git diff --quiet`); `sha` must be a commit of the checkout (`sha_unknown`); a sha the checkout
  lacks is compared by sha only.
- `check_opening(entries, *, opening, suite, git_sha, results_dir)` is `dsa bench run --split test|all`'s check (7.5):
  refused (`BenchSetupError`, exit 2, nothing written) unless a line has that `bench_run_id` (`opening_unknown`), its
  `suites` hold the suite (`opening_suite`), `git_sha` (the container's `DSA_GIT_SHA`) is set (`git_sha_missing`) and equals
  the line's (`opening_sha`), and no `*.jsonl`, `run.json` (22.8's `results/<id>/<suite>/run.json`) or `*.run.json` under
  `results_dir` names that id for that suite yet
  (`opening_used`: an opening permits one run of each suite it names; a file is for the suites its summary lines' `suite` or
  its `suites` name, and a file naming the id whose suite cannot be read counts for every suite). `openings(entries)` is the
  "test split opened N times" count.
- `counted_opening(entries, sha, *, same_code=()) -> (entry | None, reason | None)` (8.3): the first line of the sha or of a
  `same_code` sha; a later line counts instead only with `deviation` and `who: owner` (the last such line); any later line
  without both is `reopened_sha`; no line is `no_opening`.
- `release_check(sha, *, entries, spec, nightly, weekly, hermetic, opening_inputs, baselines, expected, nightly_expected,
  weekly_expected, same_code) -> ReleaseVerdict` is 8.3's rule (`expected`, `nightly_expected`, `weekly_expected` and
  `same_code` are collections, one string is a `TypeError`). Every check runs
  and every failing reason is collected (the verdict passes only with none); `lines` print each gate with its status and
  reason, diag reasons included:
  - the counted opening over `same_code` (`no_opening`, `reopened_sha`, whatever either report says);
  - `nightly`, the latest nightly live `GateReport` for the sha: missing or for another sha `nightly_missing`, a non-zero
    `gates.exit_code`, or a (gate, suite) of `gates.live_pairs(spec, run="nightly", expected=nightly_expected)` it lacks
    (the CLI's: the gating manifests of cadence `nightly`), `nightly_failed`;
  - `weekly`, the latest weekly verdict (`dsa bench weekly`: the weekly suites' live gates and `eta_calibration` in one
    `GateReport`, Revision 9 item 22.2) for the sha: missing or for another sha `weekly_missing`; a non-zero
    `gates.exit_code`, no `eta_calibration` result in it, or a pair of `live_pairs(spec, run="weekly",
    expected=weekly_expected)` it lacks, `weekly_failed` (a verdict that gated nothing it should is not a pass);
  - 21.2 item 3: one of `hermetic` with layer `hermetic`, the sha, a `replay_goldens` pass and no `not_run` result, else
    `replay_not_run`;
  - `judge_agreement` (`gates.judge_agreement_gates`) on each suite's own report (22.8), for each suite of
    `spec.judge_agreement.suites` the counted opening names (`opening_inputs(bench_run_id) -> (test-split results files,
    reports)`, the CLI's from `results/<bench_run_id>/*/` only): the one report whose `bench_run_ids` is exactly the
    opening's and whose suites are exactly that suite; each result carries its suite. None, or more than one, is that
    suite's `fail(missing_input)` (an opening naming no such suite: one `fail(missing_input)`); a fail is
    `judge_agreement_failed`;
  - the test split: the `suite_success` suites the counted opening's `suites` hold (none: `test_split_missing`) and every
    `suite_success` suite in `expected` (the CLI's: every `suite_success` suite whose manifest is gating, 22.7); per suite the
    opening's `split: test` rows that were run, per task pass@1 (tasks, not reps); an expected suite the opening does not
    name, a suite with no results file, or a file with rows none of which is a run `split: test` row of the opening, is
    `fail(missing_input)`; two results files of one suite are `fail(results_twice)` (one run per (opening, suite), 22.7:
    the verdict never depends on which is read); a summary-only file of the opening (test n 0, 22.7) joins the pool with no
    task and prints `suite_success <suite>: test n 0`; a suite with test n >= `diag_n` is gated alone
    (`gates.suite_success_gate` against its baseline, none: `diag(no_baseline)`; a row with `same_family`:
    `diag(judge_same_family)`, M8-D33); the suites below are pooled into one paired sample (`suite: "pooled"`, `numbers.n`
    the pooled n): below `diag_n` it is `diag(n<10)`, else `diag(judge_same_family)` when a pooled suite's row has
    `same_family`, else gated against the pooled suites' baselines. A fail is `suite_success_failed`. The bootstrap seed is
    `stats.seed_of([opening id])`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, Field, ValidationError, model_validator

from ds_agents.bench import stats
from ds_agents.bench.gates import (
    GateReport,
    GateResult,
    GatesSpec,
    exit_code,
    judge_agreement_gates,
    live_pairs,
    suite_success_gate,
)
from ds_agents.bench.models import BenchSetupError, Suite
from ds_agents.bench.report import BenchReport, BenchRunId, GitSha, ResultsFile
from ds_agents.ids import new_ulid
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import Frozen
from ds_agents.redact import scrub_text

__all__ = ["BENCH_RUN_ID", "LEDGER_FILE", "LedgerEntry", "ReleaseVerdict", "check_opening", "counted_opening", "ledger_path",
           "openings", "read_ledger", "release_check", "same_code", "unseal"]

LEDGER_FILE = "test_ledger.jsonl"
BENCH_RUN_ID = re.compile(r"^bench_[0-9A-HJKMNP-TV-Z]{26}$")
SUITES: frozenset[str] = frozenset(get_args(Suite))
Text = Annotated[str, Field(min_length=10, max_length=300)]


class LedgerEntry(Frozen):
    time: AwareDatetime                    # the database clock at the opening
    bench_run_id: BenchRunId
    git_sha: GitSha
    suites: tuple[str, ...]
    reason: Text
    who: Literal["owner", "lead"]          # a role, never a name (section 13 Q6)
    deviation: Text | None = None          # set only on a second or later opening of one git_sha, by the owner

    @model_validator(mode="after")
    def _owner_deviation(self) -> LedgerEntry:
        if self.deviation is not None and self.who != "owner":
            raise ValueError("a deviation is the owner's: who must be owner")
        return self


def ledger_path(root: Path) -> Path:
    return Path(root) / LEDGER_FILE


def read_ledger(path: Path) -> tuple[LedgerEntry, ...]:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise BenchSetupError("ledger_missing", f"{path.name} is absent: the repository's bench/ holds it") from None
    except (OSError, UnicodeDecodeError) as error:
        raise BenchSetupError("ledger_invalid", f"{path.name} cannot be read: {type(error).__name__}") from None
    out: list[LedgerEntry] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(LedgerEntry.model_validate_json(line))
        except ValidationError as error:
            first = error.errors()[0]
            raise BenchSetupError("ledger_invalid", f"{path.name} line {number}: {'.'.join(map(str, first['loc'])) or 'line'}: "
                                                    f"{first['msg']}") from None
    ids = [e.bench_run_id for e in out]
    if len(set(ids)) != len(ids):
        raise BenchSetupError("ledger_invalid", f"{path.name} names one bench_run_id twice")
    return tuple(out)


def openings(entries: Collection[LedgerEntry]) -> int:
    return len(entries)


# --- unseal (host) ---------------------------------------------------------------------------------------------------------


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True, text=True,
                              timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise BenchSetupError("git_unavailable", f"git cannot run: {type(error).__name__}") from None


def _git(repo: Path, *args: str) -> str:
    done = _run_git(repo, *args)
    if done.returncode != 0:
        raise BenchSetupError("git_unavailable", f"git {args[0]} failed: {done.stderr.strip()[:200]}")
    return done.stdout


def _is_commit(repo: Path, sha: str) -> bool:
    return _run_git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def same_code(repo: Path, sha: str, shas: Iterable[str]) -> frozenset[str]:
    """The `shas` (other than `sha`) whose tree equals `sha`'s apart from the ledger file: 7.5 commits each opening's line
    before the next unseal, so that commit's code is the opened sha's. `sha` must be a commit of the checkout (`sha_unknown`);
    a line's sha the checkout lacks is compared by sha only."""
    repo = Path(repo)
    if not _is_commit(repo, sha):
        raise BenchSetupError("sha_unknown", f"{sha[:12]} is not a commit of the checkout")
    out: set[str] = set()
    for other in sorted(set(shas) - {sha}):
        if not _is_commit(repo, other):
            continue
        done = _run_git(repo, "diff", "--quiet", "--no-ext-diff", "--no-textconv", other, sha, "--", ":(top)",
                        f":(top,exclude)bench/{LEDGER_FILE}")
        if done.returncode == 0:
            out.add(other)
        elif done.returncode != 1:
            raise BenchSetupError("git_unavailable", f"git diff failed: {done.stderr.strip()[:200]}")
    return frozenset(out)


def _head(repo: Path) -> str:
    sha = _git(repo, "rev-parse", "--verify", "HEAD").strip()
    if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
        raise BenchSetupError("git_unavailable", "HEAD is not a full sha")
    return sha


def _text_ok(value: str | None) -> bool:
    return value is not None and 10 <= len(value) <= 300


def unseal(repo: Path, *, suites: Sequence[str], reason: str, who: str, deviation: str | None = None,
           clock: Callable[[], datetime]) -> LedgerEntry:
    repo = Path(repo)
    if not _text_ok(reason):
        raise BenchSetupError("reason_invalid", "--reason is 10 to 300 characters")
    if scrub_text(reason) != reason:
        raise BenchSetupError("reason_invalid", "--reason holds a secret or a secret-shaped value: the ledger is committed")
    if who not in ("owner", "lead"):
        raise BenchSetupError("who_invalid", "--who is owner or lead, a role, never a name")
    if not suites or len(set(suites)) != len(suites) or not set(suites) <= SUITES:
        raise BenchSetupError("suite_unknown", f"suites are distinct names of {', '.join(sorted(SUITES))}")
    if deviation is not None and not _text_ok(deviation):
        raise BenchSetupError("deviation_invalid", "--deviation is 10 to 300 characters")
    if deviation is not None and scrub_text(deviation) != deviation:
        raise BenchSetupError("deviation_invalid", "--deviation holds a secret or a secret-shaped value: the ledger is committed")
    path = ledger_path(repo / "bench")
    dirty = _git(repo, "status", "--porcelain", "--untracked-files=all")
    if dirty.strip():
        listed = dirty.strip().splitlines()
        raise BenchSetupError("checkout_dirty", f"{len(listed)} uncommitted or untracked path(s), first {listed[0][3:][:120]!r}: "
                                                "commit first (the sha must describe what is evaluated)")
    sha = _head(repo)
    entries = read_ledger(path)
    raw = path.read_bytes()
    if raw and not raw.endswith(b"\n"):
        raise BenchSetupError("ledger_invalid", f"{path.name}'s last line has no LF: an appended line would join it")
    same = same_code(repo, sha, (e.git_sha for e in entries))
    earlier = [e for e in entries if e.git_sha == sha or e.git_sha in same]
    if earlier and (deviation is None or who != "owner"):
        raise BenchSetupError("reopened_sha", f"{sha[:12]} was opened before ({earlier[0].bench_run_id}): a later opening "
                                              "needs --deviation and --who owner (EVALUATION section 8)")
    if not earlier and deviation is not None:
        raise BenchSetupError("deviation_invalid", "a deviation is set only on a second or later opening of one sha")
    now = clock()
    entry = LedgerEntry(time=now, bench_run_id="bench_" + new_ulid(int(now.timestamp() * 1000)), git_sha=sha,
                        suites=tuple(suites), reason=reason, who=who, deviation=deviation)  # type: ignore[arg-type]
    with open(path, "ab") as f:
        f.write(jcs(entry.model_dump(mode="json")) + b"\n")
        f.flush()
        os.fsync(f.fileno())
    return entry


# --- run's opening check (container) ---------------------------------------------------------------------------------------


def _suites_named(raw: bytes) -> set[str]:
    """The suites a results file's summary lines (`suite`) or a `run.json` (`suites`) name; empty when none can be read."""
    text = raw.decode("utf-8", errors="replace")
    try:
        docs = [json.loads(text)]
    except json.JSONDecodeError:
        docs = []
        for line in text.splitlines():
            try:
                docs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    out: set[str] = set()
    for doc in docs:
        if isinstance(doc, dict):
            if isinstance(doc.get("suite"), str):
                out.add(doc["suite"])
            if isinstance(doc.get("suites"), list):
                out |= {s for s in doc["suites"] if isinstance(s, str)}
    return out


def _used(results_dir: Path, bench_run_id: str, suite: str) -> bool:
    if not Path(results_dir).is_dir():
        return False
    needle = bench_run_id.encode("ascii")
    for pattern in ("*.jsonl", "run.json", "*.run.json"):
        for path in Path(results_dir).rglob(pattern):
            raw = path.read_bytes()
            if needle in raw:
                named = _suites_named(raw)
                if not named or suite in named:          # a file whose suite cannot be read counts for every suite
                    return True
    return False


def check_opening(entries: Sequence[LedgerEntry], *, opening: str, suite: str, git_sha: str, results_dir: Path) -> LedgerEntry:
    line = next((e for e in entries if e.bench_run_id == opening), None)
    if line is None:
        raise BenchSetupError("opening_unknown", f"{opening} is not a line of the sealed ledger: dsa bench unseal writes one")
    if suite not in line.suites:
        raise BenchSetupError("opening_suite", f"{opening} opened {', '.join(line.suites)}, not {suite}")
    if not git_sha:
        raise BenchSetupError("git_sha_missing", "DSA_GIT_SHA is empty: the deploy sets the sha the image was built from")
    if git_sha != line.git_sha:
        raise BenchSetupError("opening_sha", f"{opening} opened {line.git_sha[:12]}, the image is {git_sha[:12]}")
    if _used(results_dir, opening, suite):
        raise BenchSetupError("opening_used", f"{opening} already has {suite} results: an opening permits one run of a suite")
    return line


# --- the release rule (8.3) ------------------------------------------------------------------------------------------------


def counted_opening(entries: Sequence[LedgerEntry], sha: str, *,
                    same_code: Collection[str] = ()) -> tuple[LedgerEntry | None, str | None]:
    lines = [e for e in entries if e.git_sha == sha or e.git_sha in same_code]
    if not lines:
        return None, "no_opening"
    later = lines[1:]
    if any(e.deviation is None or e.who != "owner" for e in later):
        return None, "reopened_sha"
    return (later[-1] if later else lines[0]), None


@dataclass(frozen=True)
class ReleaseVerdict:
    passed: bool
    reasons: tuple[str, ...]                 # the failing reasons, in check order
    lines: tuple[str, ...]                   # what release-check prints
    results: tuple[GateResult, ...]          # judge_agreement and the test split's suite_success results
    opening: LedgerEntry | None


def _status(r: GateResult) -> str:
    return r.status if r.reason is None else f"{r.status}({r.reason})"


def _per_task(rows: Sequence) -> dict[stats.TaskKey, float]:
    grouped: dict[stats.TaskKey, list[tuple[int, bool]]] = defaultdict(list)
    for row in rows:
        grouped[row.key].append((row.rep, row.result.success))
    return {k: stats.pass_at_1([ok for _, ok in sorted(v)]) for k, v in grouped.items()}


def _base(f: ResultsFile | None) -> dict[stats.TaskKey, float] | None:
    return None if f is None else _per_task([r for r in f.rows if r.skipped is None])


def _test_split(opening: LedgerEntry, files: Sequence[ResultsFile], spec: GatesSpec, baselines: Mapping[str, ResultsFile],
                expected: Collection[str], lines: list[str]) -> list[GateResult]:
    seed = stats.seed_of([opening.bench_run_id])
    twice = {s for s, c in Counter(f.suite for f in files).items() if c > 1}
    by_suite = {f.suite: f for f in files if f.suite not in twice}
    out: list[GateResult] = []
    pooled: dict[str, dict[stats.TaskKey, float]] = {}
    shared: set[str] = set()                                   # the suites whose rows a same-family judge scored (M8-D33)
    for suite in [s for s in spec.suite_success.suites if s in opening.suites or s in expected]:
        f = by_suite.get(suite) if suite in opening.suites else None
        if f is not None and not f.rows and f.bench_run_ids == (opening.bench_run_id,):   # the summary alone: n 0 (22.7)
            lines.append(f"suite_success {suite}: test n 0")
            pooled[suite] = {}
            continue
        rows = [] if f is None else [r for r in f.rows
                                     if r.split == "test" and r.skipped is None and r.bench_run_id == opening.bench_run_id]
        if not rows:
            why = "results_twice" if suite in twice and suite in opening.suites else "missing_input"
            out.append(GateResult(gate="suite_success", suite=suite, status="fail", reason=why))
            lines.append(f"suite_success {suite}: {_status(out[-1])}")
            continue
        if any(r.same_family for r in rows):
            shared.add(suite)
        cand = _per_task(rows)
        if len(cand) < spec.diag_n:
            pooled[suite] = cand
            continue
        base = _base(baselines.get(suite))
        delta = None if base is None else stats.paired_delta(base, cand, seed=seed)
        out.append(suite_success_gate(delta, spec, suite=suite, diag="judge_same_family" if suite in shared else None))
        lines.append(f"suite_success {suite}: {_status(out[-1])}")
    if pooled:
        cand = {k: v for values in pooled.values() for k, v in values.items()}
        names = ", ".join(sorted(pooled))
        if len(cand) < spec.diag_n:
            result = GateResult(gate="suite_success", suite="pooled", status="diag", reason=f"n<{spec.diag_n}",
                                numbers={"n": len(cand)})
        else:
            bases = [b for s in pooled if (b := _base(baselines.get(s))) is not None]
            base = {k: v for b in bases for k, v in b.items()} if bases else None
            delta = None if base is None else stats.paired_delta(base, cand, seed=seed)
            gated = suite_success_gate(delta, spec, suite="pooled", diag="judge_same_family" if shared & set(pooled) else None)
            result = gated.model_copy(update={"numbers": {**gated.numbers, "n": len(cand)}})
        out.append(result)
        lines.append(f"suite_success pooled ({names}) n {len(cand)}: {_status(result)}")
    return out


def release_check(sha: str, *, entries: Sequence[LedgerEntry], spec: GatesSpec, nightly: GateReport | None,
                  weekly: GateReport | None, hermetic: Sequence[GateReport],
                  opening_inputs: Callable[[str], tuple[Sequence[ResultsFile], Sequence[BenchReport]]],
                  baselines: Mapping[str, ResultsFile], expected: Collection[str], nightly_expected: Collection[str],
                  weekly_expected: Collection[str], same_code: Collection[str]) -> ReleaseVerdict:
    if any(isinstance(x, str) for x in (expected, nightly_expected, weekly_expected, same_code)):
        raise TypeError("expected, nightly_expected, weekly_expected and same_code are collections of names, not one string")

    def lacks(report: GateReport, run: str, suites: Collection[str]) -> bool:
        return bool(live_pairs(spec, run=run, expected=suites) - {(r.gate, r.suite) for r in report.results})

    reasons: list[str] = []
    lines: list[str] = [f"release-check {sha}"]
    results: list[GateResult] = []

    def failed(reason: str, line: str) -> None:
        reasons.append(reason)
        lines.append(f"{line}: {reason}")

    opening, why = counted_opening(entries, sha, same_code=same_code)
    if why is not None:
        failed(why, "ledger")
    else:
        lines.append(f"ledger: counted opening {opening.bench_run_id} ({opening.who}, {', '.join(opening.suites)})")
    if nightly is None or nightly.git_sha != sha:
        failed("nightly_missing", "nightly")
    elif exit_code(nightly) != 0 or lacks(nightly, "nightly", nightly_expected):
        failed("nightly_failed", "nightly")
    else:
        lines.append("nightly: pass")
    if weekly is None or weekly.git_sha != sha:
        failed("weekly_missing", "weekly")
    elif (exit_code(weekly) != 0 or not any(r.gate == "eta_calibration" for r in weekly.results)
          or lacks(weekly, "weekly", weekly_expected)):
        failed("weekly_failed", "weekly")
    else:
        lines.append("weekly: pass")
        lines += [f"eta_calibration: {_status(r)}" for r in weekly.results if r.gate == "eta_calibration"]
    replayed = any(h.layer == "hermetic" and h.git_sha == sha and all(r.status != "not_run" for r in h.results)
                   and any(r.gate == "replay_goldens" and r.status == "pass" for r in h.results) for h in hermetic)
    if not replayed:
        failed("replay_not_run", "replay_goldens")
    else:
        lines.append("replay_goldens: pass")
    files, reports = opening_inputs(opening.bench_run_id) if opening is not None else ((), ())
    agreement: list[GateResult] = []
    for suite in [s for s in spec.judge_agreement.suites if opening is not None and s in opening.suites]:
        own = [rep for rep in reports
               if rep.bench_run_ids == (opening.bench_run_id,) and [x.suite for x in rep.suites] == [suite]]
        agreement += ([r.model_copy(update={"suite": suite}) for r in judge_agreement_gates(own[0], spec)] if len(own) == 1
                      else [GateResult(gate="judge_agreement", suite=suite, status="fail", reason="missing_input")])
    if not agreement:
        agreement.append(GateResult(gate="judge_agreement", status="fail", reason="missing_input"))
    results += agreement
    lines += [f"judge_agreement{''.join(f' {x}' for x in (r.suite, r.dimension) if x)}: {_status(r)}" for r in agreement]
    if any(r.status == "fail" for r in agreement):
        failed("judge_agreement_failed", "judge_agreement")
    if opening is not None:
        if not set(spec.suite_success.suites) & set(opening.suites):
            failed("test_split_missing", "suite_success")
        else:
            split = _test_split(opening, files, spec, baselines, expected, lines)
            results += split
            if any(r.status == "fail" for r in split):
                failed("suite_success_failed", "suite_success")
    lines.append("release-check: " + ("pass" if not reasons else f"fail ({', '.join(reasons)})"))
    return ReleaseVerdict(passed=not reasons, reasons=tuple(reasons), lines=tuple(lines), results=tuple(results),
                          opening=opening)
