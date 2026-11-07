"""``dsa replay <run> --audit`` (docs/contracts/M3b.md §11.3): re-run every recorded attempt of a run from its journal.

Reads the run's journal, gate, question and outbox rows and the CAS; issues no provider call and writes nothing. Exit 0 when every
replayed attempt gives its recorded end and artifact digests, 1 when one diverges (the step and call are named), 2 when the run
cannot be read or no attempt was replayed (nothing compared is not a pass). Attempts not replayed are counted on stderr. Runs on
the selector loop on win32 (M1 section 3.2).
"""
from __future__ import annotations

import argparse
import asyncio
import sys

import psycopg

from ds_agents.config import paths
from ds_agents.db.pool import DbConfigError, connect, conninfo_from_env
from ds_agents.engine.journal import load_journal
from ds_agents.engine.replay import ReplayReport, replay_run


async def _no_provider(*_args, **_kw):
    raise RuntimeError("a replay issues no provider call")


async def _audit(run_id: str) -> ReplayReport:
    from ds_agents.agents.intake import IntakeProgram
    from ds_agents.artifacts.cas import LocalCas
    from ds_agents.engine.plan_program import PlanProgram
    from ds_agents.engine.runtime import RuntimeDeps
    from ds_agents.plan.catalogue import load_catalogue

    async with await connect(conninfo_from_env("DSA_DB_URL")) as conn:
        journal = await load_journal(conn, run_id)
    deps = RuntimeDeps(catalogue=load_catalogue(paths().cookbooks.parent), acomplete=_no_provider)
    return await replay_run(PlanProgram(deps, intake=IntakeProgram()), journal, LocalCas(paths().cas))


def _replay(args: argparse.Namespace) -> int:
    try:
        report = asyncio.run(_audit(args.run), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)
    except (LookupError, DbConfigError, psycopg.Error) as error:
        print(f"replay: {error}", file=sys.stderr)
        return 2
    for a in report.attempts:
        label = "DIFF" if not a.ok else "ok  " if a.replayed else "mark"
        print(f"{label} {a.step_id} r{a.revision} a{a.attempt}" + ("" if a.ok and a.replayed else f"  {a.reason}"))
    if report.skipped:
        print(f"replay: {report.skipped} attempt(s) not replayed (live, skipped or ended by the owner)", file=sys.stderr)
    if not any(a.replayed for a in report.attempts):
        print("replay: no attempt was replayed, so nothing was compared", file=sys.stderr)
        return 2
    return 0 if report.ok else 1


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("replay", help="re-run a recorded run from its journal and compare")
    p.add_argument("run")
    p.add_argument("--audit", action="store_true", required=True, help="compare artifact digests; no provider call")
    p.set_defaults(func=_replay)
