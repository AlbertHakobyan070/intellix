"""M8-5a part 2: `dsa bench` (docs/contracts/M8.md 7.4: the parser, `unseal` and the offline commands; `run`'s opening check;
8.1's `gate` exits; 8.3's `release-check` with 21.2 item 3).

Hermetic: a temporary git checkout, bench root and DS_AGENTS_HOME; the database clock is a fake; `run`, `nightly`, `mine` and
`review` past their argument checks are M8-5b's and refuse `not_built`."""
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ds_agents import cli, cli_bench
from ds_agents.bench import gates as g
from ds_agents.bench import ledger as L
from ds_agents.bench import report as r

from .bench.test_gates_spec import nightly_files, weekly_report
from .bench.test_report import row, wf_rows, write_results

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 26, 1, 0, tzinfo=UTC)
REASON = "the first release candidate of M8"
OPEN = "bench_01JD000000000000000000000A"
DB_NOW = cli_bench._db_now


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid", "-c", "commit.gpgsign=false",
                           "-c", "core.autocrlf=false", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A clean checkout whose bench/ holds the repository's gates.yaml and the traps and workflow manifests, and a home."""
    repo = tmp_path / "checkout"
    bench = repo / "bench"
    (bench / "suites").mkdir(parents=True)
    (bench / "baselines").mkdir()
    shutil.copy(ROOT / "bench" / "gates.yaml", bench / "gates.yaml")
    for name in ("traps-live", "workflow"):              # the nightly gating manifests: expected = traps, workflow
        shutil.copy(ROOT / "bench" / "suites" / f"{name}.yaml", bench / "suites" / f"{name}.yaml")
    (bench / "test_ledger.jsonl").write_bytes(b"")
    (bench / "baselines" / ".gitkeep").write_bytes(b"")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("DS_AGENTS_HOME", str(home))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    monkeypatch.delenv("DSA_GIT_SHA", raising=False)
    monkeypatch.setattr(cli_bench, "_repo", lambda: repo)
    monkeypatch.setattr(cli_bench, "bench_root", lambda: bench)
    clock = []
    monkeypatch.setattr(cli_bench, "_db_now", lambda: (clock.append(1), NOW)[1])
    return {"repo": repo, "bench": bench, "home": home, "clock": clock}


def run(*argv: str) -> int:
    return cli.main(["bench", *argv])


def files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def test_every_command_is_registered(capsys):
    for command in ("unseal", "run", "report", "gate", "nightly", "weekly", "ledger", "mine", "review", "release-check"):
        assert run(command, "--help") == 0


# --- unseal ----------------------------------------------------------------------------------------------------------------


def test_unseal_prints_the_id_of_the_line_it_wrote(env, capsys):
    assert run("unseal", "workflow", "--reason", REASON, "--who", "lead") == 0
    out = capsys.readouterr().out.strip().splitlines()
    (line,) = L.read_ledger(env["bench"] / "test_ledger.jsonl")
    assert out[-1] == line.bench_run_id and line.git_sha == git(env["repo"], "rev-parse", "HEAD") and env["clock"] == [1]


def test_a_refused_unseal_exits_2_and_writes_nothing(env, capsys):
    (env["repo"] / "untracked.txt").write_text("x\n", encoding="utf-8")
    before = files(env["repo"]) | files(env["home"])
    assert run("unseal", "workflow", "--reason", REASON, "--who", "lead") == 2
    assert capsys.readouterr().err.startswith("checkout_dirty: ")
    assert files(env["repo"]) | files(env["home"]) == before and env["clock"] == []
    assert (env["bench"] / "test_ledger.jsonl").read_bytes() == b""


def test_unseal_runs_on_the_host_only(env, capsys, monkeypatch):
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    assert run("unseal", "workflow", "--reason", REASON, "--who", "lead") == 2
    assert capsys.readouterr().err.startswith("host_only: ") and env["clock"] == []


def test_unseal_without_the_database_clock_exits_2_and_writes_nothing(env, capsys, monkeypatch):
    monkeypatch.setattr(cli_bench, "_db_now", DB_NOW)                 # the real clock; no DSA_DB_URL in a test (conftest)
    before = files(env["repo"])
    assert run("unseal", "workflow", "--reason", REASON, "--who", "lead") == 2
    assert capsys.readouterr().err.startswith("db_unavailable: ") and files(env["repo"]) == before
    assert (env["bench"] / "test_ledger.jsonl").read_bytes() == b""


def test_the_who_choice_is_a_role(env):
    assert run("unseal", "workflow", "--reason", REASON, "--who", "Albert") == 2


# --- run: the opening check ------------------------------------------------------------------------------------------------


def opened(env, *, suites=("workflow",), sha: str | None = None) -> L.LedgerEntry:
    e = L.LedgerEntry(time=NOW, bench_run_id=OPEN, git_sha=sha or git(env["repo"], "rev-parse", "HEAD"), suites=suites,
                      reason=REASON, who="lead")
    (env["bench"] / "test_ledger.jsonl").write_text(e.model_dump_json() + "\n", encoding="utf-8")
    return e


@pytest.mark.parametrize(("case", "code"), [
    ("no_opening", "opening_required"),
    ("unknown", "opening_unknown"),
    ("other_suite", "opening_suite"),
    ("other_sha", "opening_sha"),
    ("empty_sha", "git_sha_missing"),
    ("used", "opening_used"),
])
def test_run_on_the_test_split_refuses_and_writes_nothing(env, capsys, monkeypatch, case, code):
    e = opened(env, suites=("traps",) if case == "other_suite" else ("workflow",))
    monkeypatch.setenv("DSA_GIT_SHA", "" if case == "empty_sha" else "f" * 40 if case == "other_sha" else e.git_sha)
    results = env["home"] / "bench" / "results"
    if case == "used":
        results.mkdir(parents=True)
        write_results(results / "20261126T010000000000Z-workflow-live.jsonl", "workflow", [row("wf.t00", run=OPEN)])
    before = files(env["home"])
    opening = [] if case == "no_opening" else ["--opening", "bench_01JD000000000000000000000Z" if case == "unknown" else OPEN]
    assert run("run", "workflow", "--split", "test", *opening, "--live") == 2
    assert capsys.readouterr().err.startswith(f"{code}: ")
    assert files(env["home"]) == before


def test_run_with_a_valid_opening_reaches_the_runner_m8_5b_builds(env, capsys, monkeypatch):
    e = opened(env)
    monkeypatch.setenv("DSA_GIT_SHA", e.git_sha)
    assert run("run", "workflow", "--split", "all", "--opening", OPEN, "--live") == 2
    assert capsys.readouterr().err.startswith("not_built: ")
    assert run("run", "workflow") == 2


@pytest.mark.parametrize("command", [["nightly"], ["weekly"], ["mine", "quick-qa"], ["review", "quick-qa"]])
def test_the_m8_5b_commands_refuse_not_built(env, capsys, command):
    assert run(*command) == 2 and capsys.readouterr().err.startswith("not_built: ")


# --- ledger, report, gate ----------------------------------------------------------------------------------------------------


def test_ledger_prints_the_lines_and_the_count(env, capsys):
    assert run("ledger") == 0 and capsys.readouterr().out.strip().splitlines()[-1] == "test split opened 0 times"
    e = opened(env)
    assert run("ledger") == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert L.LedgerEntry.model_validate_json(out[0]) == e and out[-1] == "test split opened 1 times"


def test_report_writes_json_and_markdown(env, tmp_path, capsys):
    a = write_results(tmp_path / "a.jsonl", "workflow", wf_rows(3))
    base = write_results(tmp_path / "b.jsonl", "workflow", wf_rows(3, run="bench_01JD00000000000000000000CC"))
    opened(env)
    out = tmp_path / "out"
    assert run("report", str(a), "--baseline", str(base), "--out", str(out)) == 0
    got = r.BenchReport.model_validate_json((out / "report.json").read_bytes())
    assert got.ledger_openings == 1 and got.suite("workflow").paired is not None
    assert "test split opened 1 times" in (out / "report.md").read_text(encoding="utf-8")


def test_report_writes_a_fresh_stamped_folder_and_refuses_an_existing_one(env, tmp_path, capsys):
    a = write_results(tmp_path / "a.jsonl", "workflow", wf_rows(3))
    assert run("report", str(a)) == 0
    (folder,) = (env["home"] / "bench" / "reports").iterdir()
    assert files(folder) == {"report.json", "report.md"} and folder.name.endswith("Z")
    capsys.readouterr()
    assert run("report", str(a), "--out", str(folder)) == 2
    assert capsys.readouterr().err.startswith("out_exists: ")
    assert files(env["home"] / "bench" / "reports") == {f"{folder.name}/report.json", f"{folder.name}/report.md"}


def test_report_exits_2_on_unreadable_input(env, tmp_path, capsys):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{not json\n", encoding="utf-8")
    assert run("report", str(bad), "--out", str(tmp_path / "out")) == 2
    assert capsys.readouterr().err.startswith("results_invalid: ")
    assert run("report", str(tmp_path / "absent.jsonl"), "--out", str(tmp_path / "out")) == 2
    assert not (tmp_path / "out").exists()


def write_report(path: Path, report: r.BenchReport) -> Path:
    path.write_text(report.model_dump_json(), encoding="utf-8")
    return path


def test_gate_exits_on_fixture_reports(env, tmp_path, capsys):
    for name in ("p", "f", "m"):
        (tmp_path / name).mkdir()
    passing, _ = nightly_files(tmp_path / "p")
    assert run("gate", str(write_report(tmp_path / "pass.json", passing))) == 0
    assert "suite_success workflow: pass" in capsys.readouterr().out
    failing, _ = nightly_files(tmp_path / "f", cand_fail=(0, 1, 2, 3))
    assert run("gate", str(write_report(tmp_path / "fail.json", failing))) == 1
    missing, _ = nightly_files(tmp_path / "m", grounding=False)
    assert run("gate", str(write_report(tmp_path / "missing.json", missing))) == 1
    no_traps = passing.model_copy(update={"suites": tuple(s for s in passing.suites if s.suite != "traps")})
    capsys.readouterr()
    assert run("gate", str(write_report(tmp_path / "no_traps.json", no_traps))) == 1     # an expected suite is missing input
    assert "trap_recall traps: fail(missing_input)" in capsys.readouterr().out
    diag = r.build_report([r.load_results(write_results(tmp_path / "d.jsonl", "workflow", wf_rows(6)))], ledger_openings=0)
    (env["bench"] / "suites" / "traps-live.yaml").unlink()                              # expected: workflow alone
    assert run("gate", str(write_report(tmp_path / "diag.json", diag)), "--gates", str(env["bench"] / "gates.yaml")) == 0
    assert set(capsys.readouterr().out.split()) >= {"diag(n<10)"}
    assert run("gate", str(tmp_path / "absent.json")) == 2 and capsys.readouterr().err.startswith("report_invalid: ")


def test_gate_run_weekly_gates_the_weekly_manifests(env, tmp_path, capsys):
    for name in ("quick-qa", "project", "ops"):
        shutil.copy(ROOT / "bench" / "suites" / f"{name}.yaml", env["bench"] / "suites" / f"{name}.yaml")
    report = write_report(tmp_path / "weekly.json", weekly_report(tmp_path))
    assert run("gate", str(report), "--run", "weekly") == 0
    out = capsys.readouterr().out
    assert "grounding_precision quick-qa: pass" in out and "cost project: diag(n<10)" in out and "workflow" not in out
    assert run("gate", str(report)) == 1                                   # the nightly run: workflow and traps are missing
    assert "suite_success workflow: fail(missing_input)" in capsys.readouterr().out


# --- release-check ----------------------------------------------------------------------------------------------------------


SUITE_SUCCESS = ("workflow", "single-step", "quick-qa")


NIGHTLY_PAIRS = (("trap_recall", "traps"), ("suite_success", "single-step"), ("suite_success", "workflow"),
                 ("grounding_precision", "workflow"), ("cost", "single-step"), ("cost", "traps"), ("cost", "workflow"))
WEEKLY_GATES = ("suite_success", "grounding_precision", "cost")


def release_inputs(env, tmp_path, sha: str, *, replay: str = "pass", second: bool = False, report_in: str = "results",
                   weekly_sha: str | None = None, drop: tuple[str, str] | None = None) -> None:
    for name in ("single-step", "quick-qa"):                # with workflow: the gating suite_success suites
        shutil.copy(ROOT / "bench" / "suites" / f"{name}.yaml", env["bench"] / "suites" / f"{name}.yaml")
    lines = [L.LedgerEntry(time=NOW, bench_run_id=OPEN, git_sha=sha, suites=SUITE_SUCCESS, reason=REASON, who="lead")]
    if second:
        lines.append(lines[0].model_copy(update={"bench_run_id": "bench_01JD000000000000000000000B"}))
    (env["bench"] / "test_ledger.jsonl").write_text("".join(x.model_dump_json() + "\n" for x in lines), encoding="utf-8")
    reports = env["home"] / "bench" / "reports"
    reports.mkdir(parents=True)
    live = g.GateReport(layer="live", git_sha=sha, results=tuple(       # the nightly manifests: traps, workflow, single-step
        g.GateResult(gate=gate, suite=suite, status="pass") for gate, suite in NIGHTLY_PAIRS if (gate, suite) != drop))
    (reports / "20261126-nightly.gate.json").write_text(live.model_dump_json(), encoding="utf-8")
    week = g.GateReport(layer="live", git_sha=weekly_sha or sha, results=(            # the weekly manifests: quick-qa
        *(g.GateResult(gate=gate, suite="quick-qa", status="diag", reason="n<10") for gate in WEEKLY_GATES
          if (gate, "quick-qa") != drop),
        g.GateResult(gate="eta_calibration", suite="ops", status="diag", reason="n<200")))
    (reports / "20261123-weekly.gate.json").write_text(week.model_dump_json(), encoding="utf-8")
    hermetic = g.GateReport(layer="hermetic", git_sha=sha, results=(
        g.GateResult(gate="replay_goldens", status=replay, reason="pg_unavailable" if replay == "not_run" else None),))
    (reports / "ci-hermetic.gate.json").write_text(hermetic.model_dump_json(), encoding="utf-8")
    opening = env["home"] / "bench" / "results" / OPEN
    for suite in SUITE_SUCCESS:
        (opening / suite).mkdir(parents=True)
        stamp = f"20261126T010000000000Z-{suite}-live.jsonl"
        if suite == "workflow":
            path = write_results(opening / suite / stamp, "workflow", [row(f"wf.t{i:02d}", run=OPEN) | {"split": "test"}
                                                                       for i in range(7)])
        else:                                                  # no test task yet: the summary line alone, n 0
            path = opening / suite / stamp
            path.write_text(json.dumps({"suite": suite, "n": 0, "successes": 0, "cost_usd": 0.0,
                                        "wall_s": 0.0, "bench_run_id": OPEN}) + "\n", encoding="utf-8")
        report = r.build_report([r.load_results(path)], ledger_openings=1, agreement_unavailable=True)
        folder = opening / suite if report_in == "results" else reports / f"opening-{suite}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(report.model_dump_json(), encoding="utf-8")


@pytest.mark.parametrize("report_in", ["results", "reports"])
def test_release_check_passes_with_its_reasons_printed(env, tmp_path, capsys, report_in):
    sha = git(env["repo"], "rev-parse", "HEAD")             # a report under reports/ naming the opening is never read
    release_inputs(env, tmp_path, sha, report_in=report_in)
    out_of_results = report_in == "reports"
    assert run("release-check", sha) == (1 if out_of_results else 0)
    out = capsys.readouterr().out
    assert "suite_success quick-qa: test n 0" in out and "suite_success single-step: test n 0" in out
    assert "pooled (quick-qa, single-step, workflow) n 7: diag(n<10)" in out and "weekly: pass" in out
    for suite in SUITE_SUCCESS:                             # each suite's own report (22.8)
        if out_of_results:
            assert f"judge_agreement {suite}: fail(missing_input)" in out and "judge_agreement_failed" in out
        else:
            assert f"judge_agreement {suite}: diag(judge_agreement_unavailable)" in out


@pytest.mark.parametrize(("kwargs", "reason"), [({"second": True}, "reopened_sha"), ({"replay": "not_run"}, "replay_not_run"),
                                               ({"weekly_sha": "f" * 40}, "weekly_missing"),
                                               ({"drop": ("trap_recall", "traps")}, "nightly_failed"),
                                               ({"drop": ("cost", "quick-qa")}, "weekly_failed")])
def test_release_check_exits_1_with_its_reason(env, tmp_path, capsys, kwargs, reason):
    sha = git(env["repo"], "rev-parse", "HEAD")
    release_inputs(env, tmp_path, sha, **kwargs)
    assert run("release-check", sha) == 1
    assert reason in capsys.readouterr().out


def test_release_check_refuses_a_malformed_sha(env, capsys):
    assert run("release-check", "abc") == 1 and "sha_invalid" in capsys.readouterr().out


def test_release_check_counts_an_opening_of_the_same_code_under_another_sha(env, tmp_path, capsys):
    first = git(env["repo"], "rev-parse", "HEAD")
    opened = L.LedgerEntry(time=NOW, bench_run_id=OPEN, git_sha=first, suites=("workflow",), reason=REASON, who="lead")
    (env["bench"] / "test_ledger.jsonl").write_text(opened.model_dump_json() + "\n", encoding="utf-8")
    git(env["repo"], "commit", "-q", "-am", "the opening's line")      # only the ledger differs from the opened sha
    sha = git(env["repo"], "rev-parse", "HEAD")
    release_inputs(env, tmp_path, sha)
    again = opened.model_copy(update={"bench_run_id": "bench_01JD000000000000000000000B", "git_sha": sha})
    lines = opened.model_dump_json() + "\n" + again.model_dump_json() + "\n"
    (env["bench"] / "test_ledger.jsonl").write_text(lines, encoding="utf-8")
    assert run("release-check", sha) == 1
    assert "reopened_sha" in capsys.readouterr().out


def test_release_check_refuses_a_sha_the_checkout_lacks(env, tmp_path, capsys):
    sha = "0123456789abcdef0123456789abcdef01234567"
    release_inputs(env, tmp_path, sha)
    assert run("release-check", sha) == 1 and "sha_unknown" in capsys.readouterr().out


def test_release_check_needs_every_gating_suite_success_manifest(env, tmp_path, capsys):
    sha = git(env["repo"], "rev-parse", "HEAD")
    release_inputs(env, tmp_path, sha)
    shutil.rmtree(env["home"] / "bench" / "results" / OPEN / "quick-qa")
    assert run("release-check", sha) == 1
    assert "suite_success quick-qa: fail(missing_input)" in capsys.readouterr().out
    (env["bench"] / "suites" / "quick-qa.yaml").unlink()
    assert run("release-check", sha) == 1 and "suite_invalid" in capsys.readouterr().out


def _opening(env) -> Path:
    return env["home"] / "bench" / "results" / OPEN


@pytest.mark.parametrize("case", ["second_file", "suite_not_folder", "other_opening"])
def test_the_openings_results_files_are_its_own_once_per_suite(env, tmp_path, capsys, case):
    sha = git(env["repo"], "rev-parse", "HEAD")
    release_inputs(env, tmp_path, sha)
    opening = _opening(env)
    if case == "second_file":                      # a stray n 0 file sorted after the real one cannot mask the suite
        (opening / "workflow" / "zz-workflow-live.jsonl").write_text(json.dumps(
            {"suite": "workflow", "n": 0, "successes": 0, "cost_usd": 0.0, "wall_s": 0.0, "bench_run_id": OPEN}) + "\n",
            encoding="utf-8")
    elif case == "suite_not_folder":
        (opening / "quick-qa" / "20261126T010000000000Z-quick-qa-live.jsonl").unlink()
        write_results(opening / "quick-qa" / "s-workflow-live.jsonl", "workflow",
                      [row(f"wf.t{i:02d}", run=OPEN) | {"split": "test"} for i in range(7)])
    else:
        path = next((opening / "workflow").glob("*.jsonl"))
        write_results(path, "workflow", [row(f"wf.t{i:02d}", run="bench_01JD00000000000000000000ZZ") | {"split": "test"}
                                         for i in range(7)])
    assert run("release-check", sha) == 1
    out = capsys.readouterr().out
    assert "results_invalid" in out and "release-check: pass" not in out


@pytest.mark.parametrize("case", ["other_opening", "other_suite"])
def test_a_report_that_is_not_its_suites_report_of_the_opening_is_refused(env, tmp_path, capsys, case):
    sha = git(env["repo"], "rev-parse", "HEAD")
    release_inputs(env, tmp_path, sha)
    path = _opening(env) / ("workflow" if case == "other_opening" else "quick-qa") / "report.json"
    rep = r.BenchReport.model_validate_json(path.read_bytes())
    if case == "other_opening":
        rep = rep.model_copy(update={"bench_run_ids": ("bench_01JD00000000000000000000ZZ",)})
    else:
        rep = r.BenchReport.model_validate_json((_opening(env) / "workflow" / "report.json").read_bytes())
    path.write_text(rep.model_dump_json(), encoding="utf-8")
    assert run("release-check", sha) == 1
    out = capsys.readouterr().out
    assert "reports_invalid" in out and "release-check: pass" not in out
