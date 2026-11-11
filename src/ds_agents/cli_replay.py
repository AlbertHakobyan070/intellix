"""``dsa replay <run> --audit`` (docs/contracts/M3b.md §11.3): re-run every recorded attempt of a run from its journal.

Reads the run's journal, gate, question and outbox rows and the CAS; issues no provider call and writes nothing. ``--program
<module>:<factory>`` names the program that made the run (default: the production ``PlanProgram``); the factory is called with the
``RuntimeDeps`` the audit builds, whose provider fails on any call. ``--cas <dir>`` names the CAS (default ``paths().cas``, the
container view only). Exit 0 when every comparison is equal and something was compared, 1 when one diverges, a provider call was
attempted, or nothing was compared; 2 when the run, the program or the CAS cannot be read or reached. The last stdout line holds
the counts. Runs on the selector loop on win32 (M1 section 3.2).

``--cells`` (M4b section 5.5, M4-10) then re-executes the run's recorded sandbox cells on a kernel of the sandboxd named by
``DSA_SANDBOXD_URL`` / ``DSA_SANDBOXD_TOKEN`` and compares them with the journal (``engine.replay.replay_cells``). It reads the
run and writes nothing to it, issues no provider call and prints digests, sizes and offsets, never a cell's code or output. Exit 1
when a cell is a mismatch, ``replay_interrupted`` or ``unreplayable`` or none was compared; 2 when sandboxd is not configured.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import os
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import httpx
import psycopg

from ds_agents.artifacts.cas import SyncedFolderError
from ds_agents.config import PathUnavailable, paths
from ds_agents.db.pool import DbConfigError, connect, conninfo_from_env
from ds_agents.engine.journal import Journal, load_journal
from ds_agents.engine.replay import CellsReport, ReplayReport, load_cell_meta, replay_cells, replay_run

DEFAULT_PROGRAM = "ds_agents.engine.plan_program:PlanProgram"


class AuditSetupError(Exception):
    """The program or the CAS the command was given cannot be used (exit 2)."""


@dataclass(frozen=True)
class Audit:
    report: ReplayReport
    journal: Journal
    program: str
    provider_calls: int


async def _no_provider(*_args, **_kw):
    raise RuntimeError("a replay issues no provider call")


def _load_program(spec: str, deps):
    """`module:factory` -> the program it builds from `deps`; never evaluates a string."""
    module_name, sep, attr = spec.partition(":")
    if not (module_name and sep and attr) or ":" in attr:
        raise AuditSetupError(f"--program {spec!r} must be <module>:<factory>")
    try:
        factory = getattr(importlib.import_module(module_name), attr)
    except ImportError as error:
        raise AuditSetupError(f"--program {spec}: cannot import {module_name}: {error}") from error
    except AttributeError:
        raise AuditSetupError(f"--program {spec}: module {module_name} has no attribute {attr}") from None
    except Exception as error:  # noqa: BLE001 - a module that raises while importing is a setup error, named
        raise AuditSetupError(f"--program {spec}: importing {module_name} raised {type(error).__name__}: {error}") from error
    if not callable(factory):
        raise AuditSetupError(f"--program {spec}: {attr} is not callable")
    try:
        program = factory(deps)
    except Exception as error:  # noqa: BLE001 - any factory failure is a setup error, named
        raise AuditSetupError(f"--program {spec}: the factory raised {type(error).__name__}: {error}") from error
    if not callable(getattr(program, "run_step", None)):
        raise AuditSetupError(f"--program {spec}: the factory returned {type(program).__name__}, which has no run_step")
    return program


def _default_program(deps):
    from ds_agents.agents.intake import IntakeProgram
    from ds_agents.engine.plan_program import PlanProgram

    return PlanProgram(deps, intake=IntakeProgram(acomplete=deps.acomplete, t1=_t1_support(deps)))


def _t1_support(deps):
    """The T1 wiring production records with (``orchestrator._default_program``): without it the intake classify request lacks the
    catalogue block and no recorded run replays. The question timeouts are left at their defaults: a replay serves recorded
    answers and never compares a batch's timeout."""
    from ds_agents.engine import orchestrator
    from ds_agents.engines import registry

    try:
        registry.current_config()
    except registry.EngineConfigError:
        try:
            registry.load_config_sync()                          # the audit runs outside the worker: the policy needs the config
        except registry.EngineConfigError as error:
            raise AuditSetupError(f"the engines config cannot be loaded: {error}") from error
    return orchestrator.t1_support(deps.catalogue)


def _cas(cas_dir: str | None):
    from ds_agents.artifacts.cas import LocalCas

    if cas_dir is not None:
        if not Path(cas_dir).is_dir():
            raise AuditSetupError(f"--cas {cas_dir}: not a directory")
        root = Path(cas_dir)
    else:
        try:
            root = paths().cas
        except PathUnavailable as error:
            raise AuditSetupError(
                f"{error}\nrun it inside the orchestrator container "
                "(docker compose -p <project> exec orchestrator dsa replay <run> --audit) or pass --cas <dir>") from error
    try:
        return LocalCas(root)
    except SyncedFolderError as error:
        raise AuditSetupError(str(error)) from error


async def _audit(run_id: str, program_spec: str | None = None, cas_dir: str | None = None) -> Audit:
    from ds_agents.engine import orchestrator
    from ds_agents.plan.catalogue import load_catalogue

    provider_calls = 0

    async def counted(*args, **kw):
        nonlocal provider_calls
        provider_calls += 1
        return await _no_provider(*args, **kw)

    def counted_sync(*args, **kw):
        nonlocal provider_calls
        provider_calls += 1
        raise RuntimeError("a replay issues no provider call")

    # the production deps (the real egress filter, the tools registered): a replay builds the run's history (M4b section 11)
    deps = orchestrator.production_deps(catalogue=load_catalogue(paths().cookbooks.parent), acomplete=counted)
    # the facade is counted too, so a program that builds its own client instead of using `deps` is still caught
    with ExitStack() as stack:
        stack.enter_context(mock.patch("ds_agents.llm.acomplete", counted))
        stack.enter_context(mock.patch("ds_agents.llm.complete", counted_sync))
        program = _default_program(deps) if program_spec is None else _load_program(program_spec, deps)
        blobs = _cas(cas_dir)
        async with await connect(conninfo_from_env("DSA_DB_URL")) as conn:
            journal = await load_journal(conn, run_id)
        await _check_cas(journal, blobs)
        report = await replay_run(program, journal, blobs)
    return Audit(report, journal, program_spec or DEFAULT_PROGRAM + " (default)", provider_calls)


async def _check_cas(journal: Journal, blobs) -> None:
    """A CAS that lacks the first recorded blob is the wrong CAS (exit 2), not a program that diverged."""
    shas = [r.response_sha256 for _, r in sorted(journal.calls.items()) if r.status == "ok" and r.response_sha256]
    shas += [o.sha256 for a in journal.run.attempts if a.status == "succeeded" for o in a.outputs]
    if shas and not await blobs.has(shas[0]):
        raise AuditSetupError(f"--cas: the CAS does not hold the recorded blob {shas[0]}; pass the CAS this run wrote")


def _sandbox_client():
    """The sandboxd client the live tools use (``DSA_SANDBOXD_URL`` and ``DSA_SANDBOXD_TOKEN``); the token goes nowhere else."""
    from ds_agents.sandboxd.client import SandboxClient

    url, token = os.environ.get("DSA_SANDBOXD_URL"), os.environ.get("DSA_SANDBOXD_TOKEN")
    if not url or not token:
        raise AuditSetupError("--cells: DSA_SANDBOXD_URL and DSA_SANDBOXD_TOKEN must be set to reach sandboxd")
    try:
        return SandboxClient(url, token)
    except (httpx.InvalidURL, ValueError):                # a ValueError: a token httpx cannot put in a header (not ASCII)
        raise AuditSetupError("--cells: DSA_SANDBOXD_URL is not a valid URL or DSA_SANDBOXD_TOKEN is not ASCII") from None


async def _cells(run_id: str, journal: Journal, cas_dir: str | None) -> CellsReport:
    blobs = _cas(cas_dir)
    client = _sandbox_client()
    try:
        async with await connect(conninfo_from_env("DSA_DB_URL")) as conn:
            meta = await load_cell_meta(conn, run_id)
        return await replay_cells(journal, blobs, meta, client)
    finally:
        await client.aclose()


def _print_cells(report: CellsReport) -> int:
    compared = 0
    for a in report.attempts:
        good = sum(1 for c in a.calls if c.verdict == "ok")
        compared += good
        print(f"cells {'ok  ' if a.ok else 'DIFF'} {a.step_id} r{a.revision} a{a.attempt}: {good} of {len(a.calls)} call(s) "
              "re-executed equal")
        for c in a.calls:
            if c.verdict != "ok":
                print(f"  {c.verdict}: {c.detail}")
        if a.interrupted:
            print(f"  interrupted at call(s) {list(a.interrupted)}" + ("; restarted once" if a.restarted else ""))
    if report.skipped:
        print(f"replay: --cells: {report.skipped} attempt(s) not replayed (live)", file=sys.stderr)
    print(f"replay: cells attempts {len(report.attempts)}, calls re-executed equal {compared}")
    if not compared and all(a.ok for a in report.attempts):
        print("replay: --cells: nothing compared (no final attempt has a recorded cell that can be re-executed)", file=sys.stderr)
    return 0 if report.ok else 1


def _counts(audit: Audit) -> tuple[int, int, int, int]:
    """Calls compared, request sha256 equal, artifacts compared, artifact sha256 equal, over the attempts that were replayed.

    An attempt that is ok served every recorded call after a request sha256 check and agreed on its outputs. One that diverged
    states no comparison (the report does not say how far it got): it is listed as DIFF and counts for nothing.
    """
    ok = {(a.revision, a.step_id, a.attempt): True for a in audit.report.attempts if a.replayed and a.ok}
    calls = [k[:3] for k in audit.journal.calls if k[:3] in ok]
    done = [(a, ok[(a.revision, a.step_id, a.attempt)]) for a in audit.journal.run.attempts
            if (a.revision, a.step_id, a.attempt) in ok and a.status == "succeeded"]
    return (len(calls), sum(1 for k in calls if ok[k]),
            sum(len(a.outputs) for a, _ in done), sum(len(a.outputs) for a, good in done if good))


def _replay(args: argparse.Namespace) -> int:
    try:
        audit = asyncio.run(_audit(args.run, args.program, args.cas),
                            loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except (LookupError, DbConfigError, psycopg.Error, AuditSetupError) as error:
        print(f"replay: {error}", file=sys.stderr)
        return 2
    code = _print_audit(audit)
    if not getattr(args, "cells", False):
        return code
    try:
        cells = asyncio.run(_cells(args.run, audit.journal, args.cas),
                            loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except (LookupError, DbConfigError, psycopg.Error, AuditSetupError) as error:
        print(f"replay: {error}", file=sys.stderr)
        return 2
    return max(code, _print_cells(cells))


def _print_audit(audit: Audit) -> int:
    report = audit.report
    for a in report.attempts:
        label = "DIFF" if not a.ok else "ok  " if a.replayed else "mark"
        print(f"{label} {a.step_id} r{a.revision} a{a.attempt}" + ("" if a.ok and a.replayed else f"  {a.reason}"))
    if report.skipped:
        print(f"replay: {report.skipped} attempt(s) not replayed (live, skipped or ended by the owner)", file=sys.stderr)
    calls, calls_eq, arts, arts_eq = _counts(audit)
    print(f"replay: program {audit.program}; calls compared {calls}, request sha256 equal {calls_eq}, artifacts compared {arts}, "
          f"artifact sha256 equal {arts_eq}, provider calls {audit.provider_calls}")
    if audit.provider_calls:
        print("replay: the program asked for a provider call; the audit fails", file=sys.stderr)
        return 1
    if report.ok and calls + arts == 0:
        print("replay: nothing compared (no replayed attempt had a recorded call or artifact)", file=sys.stderr)
        return 1
    return 0 if report.ok else 1


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("replay", help="re-run a recorded run from its journal and compare")
    p.add_argument("run")
    p.add_argument("--audit", action="store_true", required=True, help="compare artifact digests; no provider call")
    p.add_argument("--program", metavar="MODULE:FACTORY",
                   help="the program that made the run (default: the production PlanProgram)")
    p.add_argument("--cas", metavar="DIR", help="the CAS directory (default: the container's; required on the host)")
    p.add_argument("--cells", action="store_true", help="also re-execute the recorded sandbox cells on a kernel and compare "
                                                         "(needs DSA_SANDBOXD_URL and DSA_SANDBOXD_TOKEN)")
    p.set_defaults(func=_replay)
