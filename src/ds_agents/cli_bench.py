"""``dsa bench`` (docs/contracts/M8.md 7.4; M8-5a: the parser, ``unseal`` and the offline commands; M8-5b: ``run``, ``mine``).

Contract:
- Every command of 7.4's table is registered. A setup error prints ``<code>: <message>`` on stderr and exits 2, writing
  nothing (``BenchSetupError``).
- ``unseal <suite>... --reason --who owner|lead [--deviation]`` runs in the host view only (``host_only`` else; M8-D43):
  ``ledger.unseal`` on the checkout (``_repo()``), the clock ``SELECT now()`` over ``DSA_DB_URL`` (read only once every check
  has passed; ``db_unavailable`` when it cannot be read, nothing written); prints the ``bench_run_id``.
- ``run <suite> [--split dev|test|all] [--opening] [--hermetic|--replay|--live] [--k] [--tasks] [--baseline]``: ``test`` and
  ``all`` need ``--opening`` (``opening_required``) and pass ``ledger.check_opening`` against the sealed ledger
  (``bench_root()/test_ledger.jsonl``), ``DSA_GIT_SHA`` and ``<DS_AGENTS_HOME>/bench/results``. The runner itself is M8-5b's:
  until it is built every run that passes those checks refuses ``not_built`` (exit 2, nothing written), as do ``nightly``,
  ``weekly`` (Revision 9 item 22.2), ``mine`` and ``review``.
- ``report <results.jsonl>... [--baseline <file>...] [--out <dir>]`` (offline): ``report.build_report`` with the ledger's
  opening count and the repository tasks' budgets; writes ``report.json`` and ``report.md`` to ``--out`` (default
  ``<DS_AGENTS_HOME>/bench/reports/<UTC stamp>``, 22.8), a folder that must not exist yet (``out_exists``, exit 2, nothing
  written: a report never replaces another, a run's under ``results/`` included); 0, or 2 on unreadable input (two
  baselines of one suite included).
- ``gate <report.json> [--gates bench/gates.yaml] [--run nightly|weekly]`` (offline): ``gates.apply_live`` for that run
  (default ``nightly``) with ``expected`` the suites of the manifests whose cadence is the run and that gate (22.2); prints
  one line per gate result; exits ``gates.exit_code`` (0 pass or diag, 1 a fail, missing input included), 2 on unreadable
  input (``report_invalid``).
- ``hermetic [--without-pg] [--out FILE]`` (offline, on the checkout): ``hermetic.run``, every hermetic gate of
  ``bench/gates.yaml``
  for every cookbook (ADR-0019 C1 item 3; 21.2); prints one line per gate, writes the ``GateReport`` to ``--out``; exits 1 on a
  fail or a ``not_run`` gate (``replay_goldens`` is allowed ``not_run(pg_unavailable)`` only with ``--without-pg``), 2 on a setup
  error.
- ``ledger``: prints each ledger line and ``test split opened N times``; 0 (2 on an unreadable ledger).
- ``release-check <sha>`` (8.3 with 21.2 item 3; on the host from the checkout, with git, 22.6): ``ledger.release_check``
  over files under ``<DS_AGENTS_HOME>/bench``: ``reports/*-nightly.gate.json`` and ``reports/*-weekly.gate.json`` (each the
  greatest name whose ``git_sha`` is the sha), every ``reports/*-hermetic.gate.json`` (each a ``GateReport``), the counted
  opening's results files and reports from ``results/<bench_run_id>/*/`` only (``*.jsonl`` and ``report.json``; never
  ``reports/``, 22.8), and the repository's ``bench/baselines/``. The opening's inputs are its own, once per suite, else
  refused: a ``<suite>/`` folder with more than one results file, or a results file whose suite is not its folder's or whose
  ``bench_run_ids`` is not exactly the opening's, is ``results_invalid``; a ``report.json`` whose ``bench_run_ids`` is not
  exactly the opening's or whose suites are not exactly its folder's suite is ``reports_invalid``. ``expected`` is every
  ``suite_success`` suite whose manifest is gating (22.7; a ``suite_success`` suite with no manifest is ``suite_invalid``);
  ``nightly_expected`` and ``weekly_expected`` the gating manifests of that cadence (as ``gate --run``, 22.2); ``same_code``
  from git on the checkout
  (``_repo()``; a sha it lacks is ``sha_unknown``). Prints the verdict's lines; exits 0 when it passes, else 1 (a malformed
  sha ``sha_invalid`` and unreadable input included).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from ds_agents.bench import gates, ledger, report
from ds_agents.bench import hermetic as hermetic_gates
from ds_agents.bench.models import BenchSetupError, load_tasks
from ds_agents.bench.smoke import checkout
from ds_agents.bench.suites import bench_root, load_manifests
from ds_agents.config import paths

__all__ = ["register"]

SUITES = ("quick-qa", "single-step", "workflow", "project", "traps", "external")


def _repo() -> Path:
    return checkout()


def _db_now() -> datetime:
    """The database clock (`SELECT now()` over `DSA_DB_URL`); `db_unavailable` (exit 2, nothing written) when unreadable."""
    import psycopg

    from ds_agents.db.pool import DbConfigError, conninfo_from_env

    try:
        with psycopg.connect(conninfo_from_env("DSA_DB_URL"), connect_timeout=10, application_name="dsa-bench") as conn:
            return conn.execute("SELECT now()").fetchone()[0]
    except (DbConfigError, psycopg.Error) as error:
        raise BenchSetupError("db_unavailable", f"the database clock cannot be read: {type(error).__name__}") from None


def _home() -> Path:
    return paths().home / "bench"


def _refused(error: BenchSetupError) -> int:
    print(f"{error.code}: {error.message}", file=sys.stderr)
    return 2


def _ledger() -> tuple[ledger.LedgerEntry, ...]:
    return ledger.read_ledger(ledger.ledger_path(bench_root()))


# --- the commands ----------------------------------------------------------------------------------------------------------


def _unseal(args: argparse.Namespace) -> int:
    try:
        if paths().view != "host":
            raise BenchSetupError("host_only", "dsa bench unseal runs on the host, from the checkout (M8-D43)")
        entry = ledger.unseal(_repo(), suites=tuple(args.suites), reason=args.reason, who=args.who, deviation=args.deviation,
                              clock=_db_now)
    except BenchSetupError as error:
        return _refused(error)
    print(entry.bench_run_id)
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        if args.split != "dev":
            if args.opening is None:
                raise BenchSetupError("opening_required", f"--split {args.split} needs --opening <bench_run_id> (section 7.5)")
            ledger.check_opening(_ledger(), opening=args.opening, suite=args.suite, git_sha=os.environ.get("DSA_GIT_SHA", ""),
                                 results_dir=_home() / "results")
        raise BenchSetupError("not_built", "dsa bench run is M8-5b's runner; nothing was run or written")
    except BenchSetupError as error:
        return _refused(error)


def _not_built(args: argparse.Namespace) -> int:
    return _refused(BenchSetupError("not_built", f"dsa bench {args.bench_cmd} is M8-5b's; nothing was run or written"))


def _report(args: argparse.Namespace) -> int:
    try:
        results = [report.load_results(Path(p)) for p in args.results]
        baselines: dict[str, report.ResultsFile] = {}
        for p in args.baseline:
            loaded = report.load_results(Path(p))
            if loaded.suite in baselines:
                raise BenchSetupError("baseline_invalid", f"two baselines for suite {loaded.suite}")
            baselines[loaded.suite] = loaded
        built = report.build_report(results, ledger_openings=ledger.openings(_ledger()), baselines=baselines,
                                    budgets=report.budgets_of(load_tasks(bench_root() / "tasks").values()))
        out = Path(args.out) if args.out else _home() / "reports" / f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
        if out.exists():
            raise BenchSetupError("out_exists", f"{out.name} exists: a report never replaces another (section 7.10)")
    except BenchSetupError as error:
        return _refused(error)
    js, md = report.write_report(built, out)
    print(js)
    print(md)
    return 0


def _line(r: gates.GateResult) -> str:
    where = " ".join(x for x in (r.suite, r.dimension) if x)
    status = r.status if r.reason is None else f"{r.status}({r.reason})"
    nums = ", ".join(f"{k} {v}" for k, v in r.numbers.items())
    return f"{r.gate}{' ' + where if where else ''}: {status}" + (f" [{nums}]" if nums else "")


def _read(path: Path, model, code: str):
    try:
        return model.model_validate_json(Path(path).read_bytes())
    except (OSError, ValidationError, ValueError) as error:
        raise BenchSetupError(code, f"{Path(path).name}: cannot be read: {type(error).__name__}") from None


def _gate(args: argparse.Namespace) -> int:
    try:
        built = _read(Path(args.report), report.BenchReport, "report_invalid")
        root = bench_root()
        spec = gates.load_gates(Path(args.gates) if args.gates else root / "gates.yaml")
        expected = {m.suite for m in load_manifests(root).values() if m.cadence == args.run and m.gating}
        verdict = gates.apply_live(built, spec, run=args.run, expected=expected)
    except BenchSetupError as error:
        return _refused(error)
    for r in verdict.results:
        print(_line(r))
    return gates.exit_code(verdict)


def _hermetic(args: argparse.Namespace) -> int:
    try:
        built = hermetic_gates.run(_repo(), without_pg=args.without_pg)
    except BenchSetupError as error:
        return _refused(error)
    for r in built.results:
        print(_line(r))
    if args.out:
        Path(args.out).write_text(built.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return hermetic_gates.exit_of(built, without_pg=args.without_pg)


def _show_ledger(args: argparse.Namespace) -> int:
    try:
        entries = _ledger()
    except BenchSetupError as error:
        return _refused(error)
    for e in entries:
        print(e.model_dump_json())
    print(f"test split opened {ledger.openings(entries)} times")
    return 0


def _named(folder: Path, pattern: str) -> list[Path]:
    return sorted(folder.glob(pattern)) if folder.is_dir() else []


def _release_check(args: argparse.Namespace) -> int:
    sha = args.sha
    try:
        if re.fullmatch(r"[0-9a-f]{40}", sha) is None:
            raise BenchSetupError("sha_invalid", "release-check takes a full 40-character lowercase sha")
        home, root = _home(), bench_root()
        reports_dir, results_dir = home / "reports", home / "results"
        nightlies = [g for p in _named(reports_dir, "*-nightly.gate.json")
                     if (g := _read(p, gates.GateReport, "reports_invalid")).git_sha == sha]
        weeklies = [g for p in _named(reports_dir, "*-weekly.gate.json")
                    if (g := _read(p, gates.GateReport, "reports_invalid")).git_sha == sha]
        hermetic = [_read(p, gates.GateReport, "reports_invalid") for p in _named(reports_dir, "*-hermetic.gate.json")]

        def opening_inputs(bench_run_id: str):
            folder = results_dir / bench_run_id                   # 22.8: the opening's suites, results/<id>/<suite>/
            paths = _named(folder, "*/*.jsonl")
            twice = sorted(s for s, c in Counter(p.parent.name for p in paths).items() if c > 1)
            if twice:
                raise BenchSetupError("results_invalid", f"{', '.join(twice)}: more than one results file of {bench_run_id} "
                                                         "(one run per suite, 22.7)")
            files = []
            for p in paths:
                f = report.load_results(p)
                if f.suite != p.parent.name or f.bench_run_ids != (bench_run_id,):
                    raise BenchSetupError("results_invalid", f"{p.parent.name}/{p.name} is not {p.parent.name}'s results of "
                                                             f"{bench_run_id}")
                files.append(f)
            reports = []
            for p in _named(folder, "*/report.json"):
                rep = _read(p, report.BenchReport, "reports_invalid")
                if rep.bench_run_ids != (bench_run_id,) or [x.suite for x in rep.suites] != [p.parent.name]:
                    raise BenchSetupError("reports_invalid", f"{p.parent.name}/report.json is not {p.parent.name}'s report "
                                                             f"of {bench_run_id}")
                reports.append(rep)
            return files, reports

        entries = _ledger()
        spec, manifests = gates.load_gates(root / "gates.yaml"), load_manifests(root)
        lacking = sorted(set(spec.suite_success.suites) - set(manifests))
        if lacking:
            raise BenchSetupError("suite_invalid", f"no manifest for suite_success suite {', '.join(lacking)}")
        expected = {s for s in spec.suite_success.suites if manifests[s].gating}
        cadence = {run: {m.suite for m in manifests.values() if m.cadence == run and m.gating} for run in ("nightly", "weekly")}
        verdict = ledger.release_check(sha, entries=entries, spec=spec,
                                       nightly=nightlies[-1] if nightlies else None, weekly=weeklies[-1] if weeklies else None,
                                       hermetic=hermetic, opening_inputs=opening_inputs,
                                       baselines=report.load_baselines(root / "baselines"), expected=expected,
                                       nightly_expected=cadence["nightly"], weekly_expected=cadence["weekly"],
                                       same_code=ledger.same_code(_repo(), sha, (e.git_sha for e in entries)))
    except BenchSetupError as error:
        print(f"release-check: fail ({error.code}: {error.message})")
        return 1
    for line in verdict.lines:
        print(line)
    return 0 if verdict.passed else 1


# --- the parser ------------------------------------------------------------------------------------------------------------


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("bench", help="the benchmark: unseal, run, report, gate, nightly, weekly, ledger, mine, review, "
                                            "release-check")
    sub = p.add_subparsers(dest="bench_cmd", required=True)

    u = sub.add_parser("unseal", help="open the sealed test split for HEAD's sha (host only): one ledger line")
    u.add_argument("suites", nargs="+", choices=SUITES, metavar="suite")
    u.add_argument("--reason", required=True)
    u.add_argument("--who", required=True, choices=("owner", "lead"))
    u.add_argument("--deviation")
    u.set_defaults(func=_unseal)

    r = sub.add_parser("run", help="run a suite (M8-5b's runner); test and all need --opening")
    r.add_argument("suite", choices=SUITES)
    r.add_argument("--split", choices=("dev", "test", "all"), default="dev")
    r.add_argument("--opening")
    mode = r.add_mutually_exclusive_group()
    for flag in ("--hermetic", "--replay", "--live"):
        mode.add_argument(flag, dest="mode", action="store_const", const=flag[2:])
    r.add_argument("--k", type=int)
    r.add_argument("--tasks", nargs="+", default=[])
    r.add_argument("--baseline")
    r.set_defaults(func=_run)

    rep = sub.add_parser("report", help="the report of result files, offline")
    rep.add_argument("results", nargs="+")
    rep.add_argument("--baseline", nargs="+", default=[])
    rep.add_argument("--out")
    rep.set_defaults(func=_report)

    g = sub.add_parser("gate", help="apply the live gates of bench/gates.yaml to a report")
    g.add_argument("report")
    g.add_argument("--gates")
    g.add_argument("--run", choices=("nightly", "weekly"), default="nightly")
    g.set_defaults(func=_gate)

    h = sub.add_parser("hermetic", help="every hermetic gate for every cookbook (the CI regression gate)")
    h.add_argument("--without-pg", action="store_true", help="replay_goldens is reported not_run(pg_unavailable)")
    h.add_argument("--out", help="write the GateReport JSON here")
    h.set_defaults(func=_hermetic)

    sub.add_parser("nightly", help="every nightly gating suite, then report and gate (M8-5b)").set_defaults(func=_not_built)
    sub.add_parser("weekly", help="every weekly gating suite, then report, gate --run weekly and eta_calibration "
                                  "(M8-5b)").set_defaults(func=_not_built)
    sub.add_parser("ledger", help="print the sealed ledger and its count").set_defaults(func=_show_ledger)

    m = sub.add_parser("mine", help="mine quick-qa candidates (M8-5b)")
    m.add_argument("suite", choices=("quick-qa",))
    m.add_argument("--max", type=int)
    m.set_defaults(func=_not_built)

    v = sub.add_parser("review", help="review mined quick-qa candidates (M8-5b)")
    v.add_argument("suite", choices=("quick-qa",))
    v.add_argument("--rate", action="store_true")
    v.set_defaults(func=_not_built)

    c = sub.add_parser("release-check", help="the release rule of section 8.3 for a sha")
    c.add_argument("sha")
    c.set_defaults(func=_release_check)
