"""``dsa doctor [--json] [--only NAME ...]`` (docs/contracts/M2a.md §10.6): the checks of ``ds_agents.health.doctor``.

Exit 0 when no check fails, 1 otherwise, 2 on bad arguments (argparse). Details never contain a secret value (key *names* only).
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict

from ds_agents.health.doctor import CHECK_NAMES, run_checks

_WIDTH = max(map(len, CHECK_NAMES)) + 1


def _doctor(args: argparse.Namespace) -> int:
    checks = run_checks(args.only)
    if args.json:
        print(json.dumps([asdict(c) for c in checks]))
    else:
        for c in checks:
            print(f"{c.name:<{_WIDTH}}{c.status:<6}{c.detail}")
    return 1 if any(c.status == "fail" for c in checks) else 0


def register(subparsers: argparse._SubParsersAction) -> None:
    d = subparsers.add_parser("doctor", help="check the local setup")
    d.add_argument("--json", action="store_true")
    d.add_argument("--only", nargs="+", choices=CHECK_NAMES, metavar="NAME")
    d.set_defaults(func=_doctor)
