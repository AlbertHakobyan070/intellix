"""M8-5a part 2: the sealed ledger (docs/contracts/M8.md 7.5), the opening check of `run --split test`, and the release rule
(8.3 with 21.2 item 3's `replay_not_run`).

Hermetic. The unseal tests use git in a temporary repository (no network); the database clock is a fake. The schema and the
golden of `LedgerEntry` regenerate byte-equal (`DSA_WRITE_SCHEMAS=1` rewrites them)."""
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.bench import gates as g
from ds_agents.bench import ledger as L
from ds_agents.bench import report as r
from ds_agents.bench.models import BenchSetupError

from .test_report import check_file, row, serialise, write_results

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"
NOW = datetime(2026, 11, 26, 1, 0, tzinfo=UTC)
SHA_X = "0123456789abcdef0123456789abcdef01234567"
SHA_Y = "fedcba9876543210fedcba9876543210fedcba98"
OPEN_1 = "bench_01JD000000000000000000000A"
OPEN_2 = "bench_01JD000000000000000000000B"
BASE = "bench_01JD00000000000000000000CC"
REASON = "the first release candidate of M8"


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "core.autocrlf=false", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "checkout"
    (root / "bench").mkdir(parents=True)
    (root / "bench" / "test_ledger.jsonl").write_bytes(b"")
    rubric = root / "skills" / "stats.testing" / "rubrics" / "ab.md"
    rubric.parent.mkdir(parents=True)
    rubric.write_text("rubric v1\n", encoding="utf-8")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    return root


def tree(root: Path) -> dict[str, tuple[int, int]]:
    """Every file under `root`, .git included, with its size and mtime: a refused unseal writes no file of any kind."""
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            st = path.stat()
            out[path.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


class Clock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        self.calls += 1
        return NOW


def entry(bench_run_id: str = OPEN_1, *, sha: str = SHA_X, suites=("workflow", "single-step"), who="lead", deviation=None):
    return L.LedgerEntry(time=NOW, bench_run_id=bench_run_id, git_sha=sha, suites=suites, reason=REASON, who=who,
                         deviation=deviation)


# --- the model, its schema and golden ------------------------------------------------------------------------------------

GOLDEN_ENTRY = {"time": "2026-11-26T01:00:00Z", "bench_run_id": OPEN_1, "git_sha": SHA_X, "suites": ["workflow", "single-step"],
                "reason": REASON, "who": "owner", "deviation": None}


def test_the_schema_file_is_the_generated_one():
    check_file(SCHEMAS / "bench_ledger_entry.v1.json", serialise(L.LedgerEntry.model_json_schema()))
    text = (SCHEMAS / "bench_ledger_entry.v1.json").read_bytes()
    assert text.isascii() and json.loads(text)["additionalProperties"] is False


def test_the_golden_instance_validates_and_regenerates_byte_equal():
    built = L.LedgerEntry.model_validate(GOLDEN_ENTRY)
    check_file(GOLDEN / "bench_ledger_entry.v1.json", serialise(built.model_dump(mode="json")))
    assert L.LedgerEntry.model_validate_json((GOLDEN / "bench_ledger_entry.v1.json").read_bytes()) == built


@pytest.mark.parametrize(("over", "fragment"), [
    ({"who": "Albert"}, "who"),
    ({"reason": "too short"}, "reason"),
    ({"reason": "x" * 301}, "reason"),
    ({"git_sha": "abc"}, "git_sha"),
    ({"time": "2026-11-26T01:00:00"}, "time"),
    ({"deviation": "short"}, "deviation"),
    ({"deviation": "a deviation the lead may not acknowledge", "who": "lead"}, "owner"),
])
def test_a_bad_entry_is_refused(over, fragment):
    with pytest.raises(ValidationError, match=fragment):
        L.LedgerEntry.model_validate(GOLDEN_ENTRY | over)


def test_the_repository_ledger_is_present_and_empty():
    assert (ROOT / "bench" / "test_ledger.jsonl").read_bytes() == b""
    assert L.read_ledger(ROOT / "bench" / "test_ledger.jsonl") == ()


def test_read_ledger_refuses_a_bad_line_and_a_repeated_id(tmp_path):
    path = tmp_path / "test_ledger.jsonl"
    path.write_text(entry().model_dump_json() + "\n{not json\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as bad:
        L.read_ledger(path)
    assert bad.value.code == "ledger_invalid" and "line 2" in bad.value.message
    path.write_text(entry().model_dump_json() + "\n" + entry().model_dump_json() + "\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as twice:
        L.read_ledger(path)
    assert twice.value.code == "ledger_invalid"
    with pytest.raises(BenchSetupError) as missing:
        L.read_ledger(tmp_path / "absent.jsonl")
    assert missing.value.code == "ledger_missing"


# --- unseal ----------------------------------------------------------------------------------------------------------------


def test_unseal_appends_one_line_fsynced_before_it_returns(repo, monkeypatch):
    synced = []
    real_fsync = os.fsync
    monkeypatch.setattr(L.os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd)))
    clock = Clock()
    got = L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=clock)
    assert synced and clock.calls == 1

    def first_call() -> None:                      # the opening's line is on disk before the run's first (fake) call
        on_disk = L.read_ledger(repo / "bench" / "test_ledger.jsonl")
        assert on_disk == (got,)

    first_call()
    assert got.git_sha == git(repo, "rev-parse", "HEAD") and got.time == NOW and got.suites == ("workflow",)
    assert got.who == "lead" and got.deviation is None and L.BENCH_RUN_ID.fullmatch(got.bench_run_id)
    raw = (repo / "bench" / "test_ledger.jsonl").read_bytes()
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1 and b"\r" not in raw


@pytest.mark.parametrize("dirt", ["rubric", "untracked", "staged"])
def test_unseal_refuses_a_checkout_that_is_not_clean_and_writes_nothing(repo, dirt):
    if dirt == "rubric":
        (repo / "skills" / "stats.testing" / "rubrics" / "ab.md").write_text("rubric v2, uncommitted\n", encoding="utf-8")
    elif dirt == "untracked":
        (repo / "notes.txt").write_text("an untracked file\n", encoding="utf-8")
    else:
        (repo / "src.py").write_text("x = 1\n", encoding="utf-8")
        git(repo, "add", "src.py")
    before, clock = tree(repo), Clock()
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=clock)
    assert refused.value.code == "checkout_dirty"
    assert tree(repo) == before and clock.calls == 0


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"reason": "too short"}, "reason_invalid"),
    ({"reason": "x" * 301}, "reason_invalid"),
    ({"who": "Albert"}, "who_invalid"),
    ({"suites": ()}, "suite_unknown"),
    ({"suites": ("workflow", "nightly")}, "suite_unknown"),
    ({"suites": ("workflow", "workflow")}, "suite_unknown"),
    ({"deviation": "a deviation on a first opening of the sha", "who": "owner"}, "deviation_invalid"),
])
def test_unseal_refuses_bad_arguments_and_writes_nothing(repo, kwargs, code):
    before, clock = tree(repo), Clock()
    args = {"suites": ("workflow",), "reason": REASON, "who": "lead"} | kwargs
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(repo, clock=clock, **args)
    assert refused.value.code == code and tree(repo) == before and clock.calls == 0


def test_unseal_refuses_a_reopening_without_deviation_and_owner(repo, monkeypatch):
    first = L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=Clock())
    git(repo, "commit", "-q", "-am", "the opening's line")
    monkeypatch.setattr(L, "_head", lambda root: first.git_sha)    # HEAD as the sha already opened (the line's own commit
    for kwargs in ({"who": "owner"},                                # moved HEAD on; the rule reads the ledger by sha)
                   {"who": "lead", "deviation": "the owner asked to look again at it"},
                   {"who": "lead"}):
        before, clock = tree(repo), Clock()
        with pytest.raises(BenchSetupError) as refused:
            L.unseal(repo, suites=("workflow",), reason=REASON, clock=clock, **({"who": "lead"} | kwargs))
        assert refused.value.code == "reopened_sha" and tree(repo) == before and clock.calls == 0
    again = L.unseal(repo, suites=("workflow",), reason=REASON, who="owner", deviation="the owner acknowledges a second look",
                     clock=Clock())
    assert again.git_sha == first.git_sha and again.deviation == "the owner acknowledges a second look"


def test_a_ledger_only_commit_does_not_make_a_fresh_sha(repo):
    """7.5 asks for the line to be committed before the next unseal: that commit's code is the opened sha's, so a second
    look on it is a reopening (EVALUATION section 8), while a commit that changes code is a first opening."""
    first = L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=Clock())
    git(repo, "commit", "-q", "-am", "the opening's line")
    assert git(repo, "rev-parse", "HEAD") != first.git_sha
    before, clock = tree(repo), Clock()
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=clock)
    assert refused.value.code == "reopened_sha" and tree(repo) == before and clock.calls == 0
    again = L.unseal(repo, suites=("workflow",), reason=REASON, who="owner", deviation="the owner acknowledges a second look",
                     clock=Clock())
    assert again.git_sha == git(repo, "rev-parse", "HEAD")
    entries = L.read_ledger(L.ledger_path(repo / "bench"))
    assert L.same_code(repo, again.git_sha, [e.git_sha for e in entries]) == {first.git_sha}
    assert L.counted_opening(entries, again.git_sha, same_code={first.git_sha}) == (again, None)
    git(repo, "commit", "-q", "-am", "the second line")
    (repo / "skills" / "stats.testing" / "rubrics" / "ab.md").write_text("rubric v2\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "a rubric change")
    fresh = L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=Clock())
    assert fresh.deviation is None
    entries = L.read_ledger(L.ledger_path(repo / "bench"))
    assert L.same_code(repo, fresh.git_sha, [e.git_sha for e in entries]) == frozenset()
    with pytest.raises(BenchSetupError) as unknown:
        L.same_code(repo, SHA_Y, [first.git_sha])
    assert unknown.value.code == "sha_unknown"
    assert L.same_code(repo, fresh.git_sha, [SHA_Y]) == frozenset()       # a line whose commit the checkout lacks: by sha


def test_unseal_refuses_a_ledger_whose_last_line_lacks_its_lf(repo):
    (repo / "bench" / "test_ledger.jsonl").write_bytes(entry(sha="0" * 40).model_dump_json().encode())
    git(repo, "commit", "-q", "-am", "a hand edit")
    before, clock = tree(repo), Clock()
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(repo, suites=("workflow",), reason=REASON, who="lead", clock=clock)
    assert refused.value.code == "ledger_invalid" and tree(repo) == before and clock.calls == 0


@pytest.mark.parametrize(("field", "code"), [("reason", "reason_invalid"), ("deviation", "deviation_invalid")])
def test_unseal_refuses_a_secret_in_its_free_text(repo, monkeypatch, field, code):
    fake = "fake-probe-value-0123456789abcdef"
    monkeypatch.setenv("DSA_PROBE_API_KEY", fake)
    args = {"suites": ("workflow",), "reason": REASON, "who": "owner", field: f"an opening, key {fake}"}
    before, clock = tree(repo), Clock()
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(repo, clock=clock, **args)
    assert refused.value.code == code and "secret" in refused.value.message and fake not in refused.value.message
    assert tree(repo) == before and clock.calls == 0


def test_unseal_refuses_outside_a_git_checkout(tmp_path):
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench" / "test_ledger.jsonl").write_bytes(b"")
    with pytest.raises(BenchSetupError) as refused:
        L.unseal(tmp_path, suites=("workflow",), reason=REASON, who="lead", clock=Clock())
    assert refused.value.code == "git_unavailable"


# --- the opening check of `dsa bench run --split test|all` -----------------------------------------------------------------


def test_check_opening_accepts_a_matching_unused_line(tmp_path):
    got = L.check_opening((entry(),), opening=OPEN_1, suite="workflow", git_sha=SHA_X, results_dir=tmp_path / "results")
    assert got == entry()


@pytest.mark.parametrize(("kwargs", "code"), [
    ({"opening": OPEN_2}, "opening_unknown"),
    ({"suite": "quick-qa"}, "opening_suite"),
    ({"git_sha": SHA_Y}, "opening_sha"),
    ({"git_sha": ""}, "git_sha_missing"),
    ({"used": True}, "opening_used"),
])
def test_check_opening_refuses(tmp_path, kwargs, code):
    results = tmp_path / "results"
    results.mkdir()
    if kwargs.pop("used", False):
        write_results(results / "20261126T010000000000Z-workflow-live.jsonl", "workflow",
                      [row("wf.t00", run=OPEN_1) | {"split": "test"}])
    args = {"opening": OPEN_1, "suite": "workflow", "git_sha": SHA_X} | kwargs
    with pytest.raises(BenchSetupError) as refused:
        L.check_opening((entry(),), results_dir=results, **args)
    assert refused.value.code == code


def test_an_opening_permits_one_run_of_each_suite_it_names(tmp_path):
    results = tmp_path / "results"
    (results / OPEN_1 / "single-step").mkdir(parents=True)
    both = entry(suites=("workflow", "single-step", "quick-qa"))
    write_results(results / OPEN_1 / "single-step" / "s-single-step-live.jsonl", "single-step",
                  [row("ss.t00", run=OPEN_1) | {"split": "test"}])
    assert L.check_opening((both,), opening=OPEN_1, suite="workflow", git_sha=SHA_X, results_dir=results) == both
    with pytest.raises(BenchSetupError) as used:
        L.check_opening((both,), opening=OPEN_1, suite="single-step", git_sha=SHA_X, results_dir=results)
    assert used.value.code == "opening_used"
    empty = results / OPEN_1 / "quick-qa"                           # a test split with no task: n 0, still its one run
    empty.mkdir()
    (empty / "s-quick-qa-live.jsonl").write_text(json.dumps(empty_summary("quick-qa")) + "\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as used_empty:
        L.check_opening((both,), opening=OPEN_1, suite="quick-qa", git_sha=SHA_X, results_dir=results)
    assert used_empty.value.code == "opening_used"
    run_json = {"bench_run_id": OPEN_1, "suites": ["workflow"], "split": "test"}
    (results / OPEN_1 / "workflow").mkdir()                        # 22.8: a run writes results/<id>/<suite>/run.json
    (results / OPEN_1 / "workflow" / "run.json").write_text(json.dumps(run_json, indent=2), encoding="utf-8")
    with pytest.raises(BenchSetupError) as by_run_json:
        L.check_opening((both,), opening=OPEN_1, suite="workflow", git_sha=SHA_X, results_dir=results)
    assert by_run_json.value.code == "opening_used"
    (results / OPEN_1 / "workflow" / "run.json").unlink()
    (results / "crashed.jsonl").write_text(json.dumps(row("wf.t00", run=OPEN_1)) + "\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as unreadable:              # no summary line: its suite is unknown, so it is used
        L.check_opening((both,), opening=OPEN_1, suite="workflow", git_sha=SHA_X, results_dir=results)
    assert unreadable.value.code == "opening_used"


def test_openings_counts_every_line():
    assert L.openings(()) == 0 and L.openings((entry(), entry(OPEN_2))) == 2


# --- the counted opening and the release rule -------------------------------------------------------------------------------


def test_the_counted_opening():
    assert L.counted_opening((), SHA_X) == (None, "no_opening")
    assert L.counted_opening((entry(), entry(OPEN_2, sha=SHA_Y)), SHA_X) == (entry(), None)
    owner = entry(OPEN_2, who="owner", deviation="the owner acknowledges a second look")
    assert L.counted_opening((entry(), owner), SHA_X) == (owner, None)
    assert L.counted_opening((entry(), entry(OPEN_2)), SHA_X) == (None, "reopened_sha")


def spec() -> g.GatesSpec:
    return g.load_gates(ROOT / "bench" / "gates.yaml")


NIGHTLY = ("single-step", "workflow")                              # the nightly gating manifests release_check is given
WEEKLY = ("quick-qa", "project")
NIGHTLY_PAIRS = (("suite_success", "workflow"), ("suite_success", "single-step"), ("grounding_precision", "workflow"),
                 ("cost", "single-step"), ("cost", "workflow"))
WEEKLY_PAIRS = (("suite_success", "quick-qa"), ("grounding_precision", "quick-qa"), ("cost", "quick-qa"), ("cost", "project"))


def nightly(sha: str = SHA_X, status: str = "pass") -> g.GateReport:
    """Every (gate, suite) the nightly run gates for NIGHTLY (22.2); the first carries `status`."""
    return g.GateReport(layer="live", git_sha=sha, results=tuple(
        g.GateResult(gate=gate, suite=suite, status=status if i == 0 else "pass")
        for i, (gate, suite) in enumerate(NIGHTLY_PAIRS)))


def weekly(sha: str = SHA_X, status: str = "diag", qa: str = "pass") -> g.GateReport:
    reason = "n<200" if status == "diag" else None
    return g.GateReport(layer="live", git_sha=sha, results=(
        *(g.GateResult(gate=gate, suite=suite, status=qa if i == 0 else "pass") for i, (gate, suite) in enumerate(WEEKLY_PAIRS)),
        g.GateResult(gate="eta_calibration", suite="ops", status=status, reason=reason)))


def empty_summary(suite: str, opening: str = OPEN_1) -> dict:
    """The summary line alone: a test-split run of a suite with no test task (22.7)."""
    return {"suite": suite, "n": 0, "successes": 0, "cost_usd": 0.0, "wall_s": 0.0, "bench_run_id": opening}


def hermetic(sha: str = SHA_X, replay: str = "pass") -> g.GateReport:
    reason = "pg_unavailable" if replay == "not_run" else None
    return g.GateReport(layer="hermetic", git_sha=sha, results=(
        g.GateResult(gate="cookbook_goldens", status="pass"), g.GateResult(gate="replay_goldens", status=replay, reason=reason)))


def split_rows(opening: str, suite: str, n: int, *, fail: tuple[int, ...] = ()) -> list[dict]:
    prefix = {"workflow": "wf", "single-step": "ss"}[suite]
    return [row(f"{prefix}.t{i:02d}", ok=i not in fail, run=opening) | {"split": "test"} for i in range(n)]


class Inputs:
    """What `release_check` reads for an opening: its test-split results files and each suite's report."""

    def __init__(self, tmp_path: Path, files: dict[str, dict[str, int | tuple]], *, agreement_unavailable: bool = True) -> None:
        self.by_id: dict[str, tuple[list[r.ResultsFile], list[r.BenchReport]]] = {}
        for opening, suites in files.items():
            loaded = []
            for suite, spec_ in suites.items():
                n, fail = spec_ if isinstance(spec_, tuple) else (spec_, ())
                path = write_results(tmp_path / f"{opening}-{suite}.jsonl", suite, split_rows(opening, suite, n, fail=fail))
                loaded.append(r.load_results(path))
            reports = [r.build_report([f], ledger_openings=1, agreement_unavailable=agreement_unavailable) for f in loaded]
            self.by_id[opening] = (loaded, reports)              # 22.8: one report per suite, results/<id>/<suite>/

    def __call__(self, bench_run_id: str):
        return self.by_id.get(bench_run_id, ([], []))


def baselines(tmp_path: Path, **suites: int) -> dict[str, r.ResultsFile]:
    out = {}
    for suite, n in suites.items():
        out[suite] = r.load_results(write_results(tmp_path / f"base-{suite}.jsonl", suite, split_rows(BASE, suite, n)))
    return out


def check(tmp_path, *, entries=(None,), files=None, base=None, **over) -> L.ReleaseVerdict:
    entries = tuple(entry() if e is None else e for e in entries)
    files = {OPEN_1: {"workflow": 7, "single-step": 12}} if files is None else files
    args = {"entries": entries, "spec": spec(), "nightly": nightly(), "weekly": weekly(), "hermetic": (hermetic(),),
            "opening_inputs": Inputs(tmp_path, files), "baselines": base or {}, "expected": ("single-step", "workflow"),
            "nightly_expected": NIGHTLY, "weekly_expected": WEEKLY, "same_code": ()} | over
    return L.release_check(SHA_X, **args)


def test_release_check_golden_the_pooled_test_split(tmp_path):
    got = check(tmp_path)                     # 8.3's golden: test n 7 for workflow and 12 for single-step, no baseline
    ss = next(x for x in got.results if x.gate == "suite_success" and x.suite == "single-step")
    pooled = next(x for x in got.results if x.gate == "suite_success" and x.suite == "pooled")
    assert (ss.status, ss.reason) == ("diag", "no_baseline")
    assert (pooled.status, pooled.reason, pooled.numbers["n"]) == ("diag", "n<10", 7)
    text = "\n".join(got.lines)
    assert "single-step: diag(no_baseline)" in text and "pooled (workflow) n 7: diag(n<10)" in text
    assert got.passed and got.reasons == ()


def test_release_check_with_a_baseline_gates_single_step_and_still_pools_the_rest(tmp_path):
    got = check(tmp_path, base=baselines(tmp_path, **{"single-step": 12, "workflow": 7}))
    ss = next(x for x in got.results if x.gate == "suite_success" and x.suite == "single-step")
    pooled = next(x for x in got.results if x.gate == "suite_success" and x.suite == "pooled")
    assert ss.status == "pass" and ss.numbers["n"] == 12 and (pooled.status, pooled.reason) == ("diag", "n<10")
    assert got.passed
    failing = check(tmp_path, files={OPEN_1: {"workflow": 7, "single-step": (12, (0, 1, 2, 3))}},
                    base=baselines(tmp_path, **{"single-step": 12}))
    assert not failing.passed and failing.reasons == ("suite_success_failed",)


def test_release_check_pools_small_suites_to_ten_and_gates_the_pool(tmp_path):
    files = {OPEN_1: {"workflow": 7, "single-step": 5}}
    got = check(tmp_path, files=files, base=baselines(tmp_path, **{"single-step": 5, "workflow": 7}))
    pooled = next(x for x in got.results if x.gate == "suite_success" and x.suite == "pooled")
    assert pooled.status == "pass" and pooled.numbers["n"] == 12 and got.passed
    assert "pooled (single-step, workflow) n 12: pass" in "\n".join(got.lines)


def test_release_check_golden_a_reopened_sha_fails_whatever_either_report_says(tmp_path):
    first_fails = {OPEN_1: {"single-step": (12, tuple(range(8)))}, OPEN_2: {"single-step": 12}}
    base = baselines(tmp_path, **{"single-step": 12})
    got = check(tmp_path, entries=(entry(), entry(OPEN_2)), files=first_fails, base=base)
    assert not got.passed and "reopened_sha" in got.reasons and "reopened_sha" in "\n".join(got.lines)


def test_release_check_counts_an_owner_deviation(tmp_path):
    files = {OPEN_1: {"single-step": (12, tuple(range(8)))}, OPEN_2: {"single-step": 12}}
    owner = entry(OPEN_2, suites=("single-step",), who="owner", deviation="the owner acknowledges a second look")
    got = check(tmp_path, entries=(entry(suites=("single-step",)), owner), files=files,
                base=baselines(tmp_path, **{"single-step": 12}), expected=("single-step",))
    assert got.passed and got.opening == owner


@pytest.mark.parametrize(("over", "reason"), [
    ({"hermetic": ()}, "replay_not_run"),
    ({"hermetic": (hermetic(replay="not_run"),)}, "replay_not_run"),
    ({"hermetic": (hermetic(sha=SHA_Y),)}, "replay_not_run"),
    ({"hermetic": (hermetic(replay="fail"),)}, "replay_not_run"),
    ({"nightly": None}, "nightly_missing"),
    ({"nightly": nightly(sha=SHA_Y)}, "nightly_missing"),
    ({"nightly": nightly(status="fail")}, "nightly_failed"),
    ({"weekly": None}, "weekly_missing"),
    ({"weekly": weekly(sha=SHA_Y)}, "weekly_missing"),
    ({"weekly": weekly(status="fail")}, "weekly_failed"),
    ({"entries": ()}, "no_opening"),
])
def test_release_check_refuses(tmp_path, over, reason):
    got = check(tmp_path, **over)
    assert not got.passed and reason in got.reasons and any(reason in line for line in got.lines)


def test_release_check_judge_agreement_missing_fails_and_a_missing_opened_suite_fails(tmp_path):
    no_report = check(tmp_path, opening_inputs=lambda _id: ([], []))
    assert not no_report.passed and "judge_agreement_failed" in no_report.reasons
    lacks = check(tmp_path, entries=(entry(suites=("workflow", "single-step")),), files={OPEN_1: {"workflow": 7}})
    ss = next(x for x in lacks.results if x.gate == "suite_success" and x.suite == "single-step")
    assert (ss.status, ss.reason) == ("fail", "missing_input") and "suite_success_failed" in lacks.reasons
    unopened = check(tmp_path, entries=(entry(suites=("traps",)),), files={OPEN_1: {}})
    assert not unopened.passed and "test_split_missing" in unopened.reasons


def test_release_check_counts_a_same_code_sha_as_the_sha(tmp_path):
    files = {OPEN_1: {"workflow": 7, "single-step": 12}, OPEN_2: {"workflow": 7, "single-step": 12}}
    later = entry(OPEN_2, sha=SHA_Y)                       # SHA_Y differs from SHA_X only in the ledger line's commit
    alone = check(tmp_path, entries=(entry(), later), files=files)
    assert alone.passed and alone.opening == entry()
    got = L.release_check(SHA_Y, entries=(entry(), later), spec=spec(), nightly=nightly(SHA_Y), weekly=weekly(),
                          hermetic=(hermetic(SHA_Y),), opening_inputs=Inputs(tmp_path, files), baselines={},
                          expected=("single-step", "workflow"), nightly_expected=NIGHTLY, weekly_expected=WEEKLY,
                          same_code={SHA_X})
    assert not got.passed and "reopened_sha" in got.reasons


def test_release_check_a_same_family_judge_makes_the_suite_diag(tmp_path):
    rows = [row(f"ss.t{i:02d}", ok=i >= 4, run=OPEN_1) | {"split": "test", "same_family": True, "judged": "judged"}
            for i in range(12)]
    f = r.load_results(write_results(tmp_path / "o.jsonl", "single-step", rows))
    rep = r.build_report([f], ledger_openings=1, agreement_unavailable=True)
    got = check(tmp_path, entries=(entry(suites=("single-step",)),), opening_inputs=lambda _i: ([f], [rep]),
                base=baselines(tmp_path, **{"single-step": 12}), expected=("single-step",))
    ss = next(x for x in got.results if x.gate == "suite_success" and x.suite == "single-step")
    assert (ss.status, ss.reason) == ("diag", "judge_same_family") and got.passed
    assert "single-step: diag(judge_same_family)" in "\n".join(got.lines)
    small = [row(f"ss.t{i:02d}", ok=i >= 4, run=OPEN_1) | {"split": "test", "same_family": True, "judged": "judged"}
             for i in range(5)]
    wf = r.load_results(write_results(tmp_path / "w.jsonl", "workflow", split_rows(OPEN_1, "workflow", 7)))
    ss5 = r.load_results(write_results(tmp_path / "s5.jsonl", "single-step", small))
    each = [r.build_report([f_], ledger_openings=1, agreement_unavailable=True) for f_ in (wf, ss5)]
    pooled = check(tmp_path, opening_inputs=lambda _i: ([wf, ss5], each),
                   base=baselines(tmp_path, **{"single-step": 5, "workflow": 7}))
    pool = next(x for x in pooled.results if x.gate == "suite_success" and x.suite == "pooled")
    assert (pool.status, pool.reason, pool.numbers["n"]) == ("diag", "judge_same_family", 12) and pooled.passed


def test_release_check_needs_every_expected_suite_not_only_the_opened_ones(tmp_path):
    files = {OPEN_1: {"single-step": (12, (0, 1, 2, 3))}}
    got = check(tmp_path, entries=(entry(suites=("single-step",)),), files=files)
    wf = next(x for x in got.results if x.gate == "suite_success" and x.suite == "workflow")
    assert (wf.status, wf.reason) == ("fail", "missing_input") and "suite_success_failed" in got.reasons
    with pytest.raises(TypeError):
        check(tmp_path, expected="workflow")


def test_release_check_needs_the_shas_weekly_verdict(tmp_path):
    other = check(tmp_path, weekly=weekly(sha=SHA_Y))
    assert not other.passed and other.reasons == ("weekly_missing",)
    qa_fails = check(tmp_path, weekly=weekly(qa="fail"))
    assert not qa_fails.passed and qa_fails.reasons == ("weekly_failed",)
    no_eta = check(tmp_path, weekly=g.GateReport(layer="live", git_sha=SHA_X, results=(
        g.GateResult(gate="suite_success", suite="quick-qa", status="pass"),)))
    assert no_eta.reasons == ("weekly_failed",)                     # eta_calibration is part of the weekly verdict (22.2)
    passing = check(tmp_path)
    assert passing.passed and "weekly: pass" in passing.lines and "eta_calibration: diag(n<200)" in passing.lines


def test_release_check_requires_quick_qa_and_an_empty_test_split_pools_to_diag(tmp_path):
    three = entry(suites=("workflow", "single-step", "quick-qa"))
    files, reports = Inputs(tmp_path, {OPEN_1: {"workflow": 7, "single-step": 12}})(OPEN_1)
    empty = tmp_path / "qa.jsonl"
    empty.write_text(json.dumps(empty_summary("quick-qa")) + "\n", encoding="utf-8")
    reports = [*reports, r.build_report([r.load_results(empty)], ledger_openings=1, agreement_unavailable=True)]
    expected = ("single-step", "workflow", "quick-qa")
    got = check(tmp_path, entries=(three,), opening_inputs=lambda _i: ([*files, r.load_results(empty)], reports),
                expected=expected)
    ss = next(x for x in got.results if x.gate == "suite_success" and x.suite == "single-step")
    pooled = next(x for x in got.results if x.gate == "suite_success" and x.suite == "pooled")
    assert (ss.status, ss.reason) == ("diag", "no_baseline")
    assert (pooled.status, pooled.reason, pooled.numbers["n"]) == ("diag", "n<10", 7)
    text = "\n".join(got.lines)
    assert "suite_success quick-qa: test n 0" in text and "pooled (quick-qa, workflow) n 7: diag(n<10)" in text
    assert got.passed
    lacking = check(tmp_path, entries=(three,), opening_inputs=lambda _i: (files, reports), expected=expected)
    qa = next(x for x in lacking.results if x.gate == "suite_success" and x.suite == "quick-qa")
    assert (qa.status, qa.reason) == ("fail", "missing_input") and not lacking.passed
    unnamed = check(tmp_path, opening_inputs=lambda _i: ([*files, r.load_results(empty)], reports), expected=expected)
    assert "suite_success_failed" in unnamed.reasons                # the opening does not name quick-qa


def test_each_suite_report_of_the_opening_is_gated_for_agreement(tmp_path):
    files, _ = Inputs(tmp_path, {OPEN_1: {"workflow": 7, "single-step": 12}})(OPEN_1)
    agree = {"method": ([0, 0.5, 1] * 10, [0, 0.5, 1] * 10)}
    disagree = {"method": ([0, 1] * 15, [1, 0] * 15)}
    good = r.build_report([files[0]], ledger_openings=1, agreement=agree)
    good_ss = r.build_report([files[1]], ledger_openings=1, agreement=agree)
    bad = r.build_report([files[1]], ledger_openings=1, agreement=disagree)
    passing = check(tmp_path, opening_inputs=lambda _i: (files, [good, good_ss]))
    agreement = [(x.suite, x.status) for x in passing.results if x.gate == "judge_agreement"]
    assert passing.passed and agreement == [("single-step", "pass"), ("workflow", "pass")]
    assert "judge_agreement workflow method: pass" in passing.lines
    got = check(tmp_path, opening_inputs=lambda _i: (files, [good, bad]))
    assert [(x.suite, x.status) for x in got.results if x.gate == "judge_agreement"] == [("single-step", "fail"),
                                                                                          ("workflow", "pass")]
    assert not got.passed and got.reasons == ("judge_agreement_failed",)


# --- review r2: every input of the release is the opening's own, once ------------------------------------------------------


def test_release_check_weekly_without_quick_qa_gates_is_weekly_failed(tmp_path):
    assert g.live_pairs(spec(), run="weekly", expected=WEEKLY) == frozenset(WEEKLY_PAIRS)
    assert g.live_pairs(spec(), run="nightly", expected=NIGHTLY) == frozenset(NIGHTLY_PAIRS)
    eta_only = g.GateReport(layer="ops", git_sha=SHA_X, results=(
        g.GateResult(gate="eta_calibration", suite="ops", status="diag", reason="n<200"),))
    assert check(tmp_path, weekly=eta_only).reasons == ("weekly_failed",)    # the pre-22.2 "weekly ops" verdict
    traps_only = g.GateReport(layer="live", git_sha=SHA_X, results=(
        g.GateResult(gate="trap_recall", suite="traps", status="pass"),))
    assert check(tmp_path, nightly=traps_only).reasons == ("nightly_failed",)
    lacks_one = nightly().model_copy(update={"results": nightly().results[:-1]})
    assert check(tmp_path, nightly=lacks_one).reasons == ("nightly_failed",)
    with pytest.raises(TypeError):
        check(tmp_path, weekly_expected="quick-qa")


def test_two_results_files_of_one_suite_are_refused(tmp_path):
    bad = r.load_results(write_results(tmp_path / "bad.jsonl", "single-step",
                                       split_rows(OPEN_1, "single-step", 12, fail=tuple(range(8)))))
    good = r.load_results(write_results(tmp_path / "good.jsonl", "single-step", split_rows(OPEN_1, "single-step", 12)))
    reports = [r.build_report([good], ledger_openings=1, agreement_unavailable=True)]
    base = baselines(tmp_path, **{"single-step": 12})
    for files in ([bad, good], [good, bad]):                       # the verdict never depends on the files' order
        got = check(tmp_path, entries=(entry(suites=("single-step",)),), opening_inputs=lambda _i, f=files: (f, reports),
                    base=base, expected=("single-step",))
        ss = [x for x in got.results if x.gate == "suite_success"]
        assert [(x.suite, x.status, x.reason) for x in ss] == [("single-step", "fail", "results_twice")]
        assert got.reasons == ("suite_success_failed",) and "suite_success single-step: fail(results_twice)" in got.lines


@pytest.mark.parametrize("rows", [
    split_rows(OPEN_2, "workflow", 12, fail=tuple(range(12))),                                    # another opening's rows
    [x | {"skipped": "budget"} for x in split_rows(OPEN_1, "workflow", 12)],                      # every row skipped
    [x | {"split": "dev"} for x in split_rows(OPEN_1, "workflow", 12, fail=tuple(range(12)))],    # no test row
], ids=["other_opening", "all_skipped", "all_dev"])
def test_a_results_file_with_rows_but_none_of_the_openings_test_split_is_missing_input(tmp_path, rows):
    files, reports = Inputs(tmp_path, {OPEN_1: {"single-step": 12}})(OPEN_1)
    wf = r.load_results(write_results(tmp_path / "wf.jsonl", "workflow", rows))
    wf_report = r.build_report([wf], ledger_openings=1, agreement_unavailable=True)
    reports = [*reports, wf_report.model_copy(update={"bench_run_ids": (OPEN_1,)})]
    got = check(tmp_path, opening_inputs=lambda _i: ([*files, wf], reports))
    flow = next(x for x in got.results if x.gate == "suite_success" and x.suite == "workflow")
    assert (flow.status, flow.reason) == ("fail", "missing_input") and got.reasons == ("suite_success_failed",)
    assert "suite_success workflow: test n 0" not in got.lines


def test_an_empty_test_split_of_another_opening_is_missing_input(tmp_path):
    files, reports = Inputs(tmp_path, {OPEN_1: {"single-step": 12}})(OPEN_1)
    other = tmp_path / "wf0.jsonl"
    other.write_text(json.dumps(empty_summary("workflow", opening=OPEN_2)) + "\n", encoding="utf-8")
    wf = r.load_results(other)
    wf_report = r.build_report([wf], ledger_openings=1, agreement_unavailable=True)
    got = check(tmp_path, opening_inputs=lambda _i: ([*files, wf], [*reports, wf_report.model_copy(
        update={"bench_run_ids": (OPEN_1,)})]))
    flow = next(x for x in got.results if x.gate == "suite_success" and x.suite == "workflow")
    assert (flow.status, flow.reason) == ("fail", "missing_input") and got.reasons == ("suite_success_failed",)


def test_each_opened_suite_needs_its_own_report_of_the_opening(tmp_path):
    files, _ = Inputs(tmp_path, {OPEN_1: {"workflow": 7, "single-step": 12}})(OPEN_1)
    foreign, _ = Inputs(tmp_path, {OPEN_2: {"single-step": 12}})(OPEN_2)
    stranger = r.build_report(foreign, ledger_openings=1, agreement_unavailable=True)
    assert stranger.bench_run_ids == (OPEN_2,)
    got = check(tmp_path, opening_inputs=lambda _i: (files, [stranger]))
    agreement = [(x.suite, x.status, x.reason) for x in got.results if x.gate == "judge_agreement"]
    assert agreement == [("single-step", "fail", "missing_input"), ("workflow", "fail", "missing_input")]
    assert got.reasons == ("judge_agreement_failed",) and "judge_agreement workflow: fail(missing_input)" in got.lines
    both = r.build_report(files, ledger_openings=1, agreement_unavailable=True)    # one report of two suites is neither's
    assert check(tmp_path, opening_inputs=lambda _i: (files, [both])).reasons == ("judge_agreement_failed",)
    own = [r.build_report([f], ledger_openings=1, agreement_unavailable=True) for f in files]
    twice = check(tmp_path, opening_inputs=lambda _i: (files, [*own, own[0]]))
    assert twice.reasons == ("judge_agreement_failed",)                             # two reports of one suite: neither
    assert check(tmp_path, opening_inputs=lambda _i: (files, own)).passed
