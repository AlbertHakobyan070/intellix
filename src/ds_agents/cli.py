"""``dsa`` CLI: ``dsa --version``, ``dsa doctor [--json] [--only NAME ...]``, and the commands of the ``ds_agents.cli_*`` modules.

``main`` builds the parser, then imports every module ``ds_agents.cli_*`` (``pkgutil.iter_modules`` over the ``ds_agents``
package, in name order) and calls its ``register(subparsers) -> None``; a command sets ``set_defaults(func=handler)`` with
``handler(args) -> int`` as the exit code. A failing import propagates: no command is skipped silently
(docs/contracts/M1.md §10.1).

``dsa doctor`` (M0 stub): exit 0 if no check is "fail", 1 otherwise, 2 on bad arguments. Details never contain secret values
(provider key *names* only). Moves to ``health/doctor.py`` in M2-6.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import pkgutil
import socket
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from importlib import metadata
from typing import Literal
from urllib.parse import urlsplit

import ds_agents

CheckStatus = Literal["ok", "warn", "fail", "skip"]
CHECK_NAMES = ("python", "home", "engines", "docker", "postgres")
_DEFAULT_DB = "postgresql://127.0.0.1:55432"


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str  # human line; never a secret value (key *names* only)


def _python() -> DoctorCheck:
    v = sys.version_info
    return DoctorCheck("python", "ok" if v[:2] == (3, 12) else "fail", f"Python {v[0]}.{v[1]}.{v[2]}")


def _home() -> DoctorCheck:
    from ds_agents.config import paths

    home = paths().home
    return DoctorCheck("home", "ok" if home.exists() else "warn", f"{home}" + ("" if home.exists() else " (missing)"))


def _engines() -> DoctorCheck:
    from ds_agents.engines.registry import EngineConfigError, load_config_sync, static_problems

    try:
        problems = static_problems(load_config_sync())
    except EngineConfigError as e:
        return DoctorCheck("engines", "fail", str(e))
    if problems:
        return DoctorCheck("engines", "warn", "; ".join(problems))
    return DoctorCheck("engines", "ok", "engines config valid")


def _docker() -> DoctorCheck:
    try:
        p = subprocess.run(["docker", "version", "--format", "json"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        return DoctorCheck("docker", "fail", f"docker CLI unavailable ({type(e).__name__})")
    try:
        ver = json.loads(p.stdout)["Server"]["Version"]
        major = int(ver.split(".")[0])
    except (ValueError, KeyError, TypeError, AttributeError):
        return DoctorCheck("docker", "fail", "docker daemon not reachable")
    if major < 26:
        return DoctorCheck("docker", "warn", f"server {ver} < 26: volume-subpath unavailable")
    return DoctorCheck("docker", "ok", f"server {ver}")


def _db_host_port(url: str) -> tuple[str | None, int]:
    """(host, port) of a postgres URL, or (None, 0) if malformed. The password may hold unescaped '/', '?', '#', '@':
    the userinfo ends at the *last* '@' of the authority-ish text, so it can never be mistaken for host or port."""
    _, sep, rest = url.partition("://")
    if not sep:
        return None, 0
    head = rest.rsplit("@", 1)[-1] if "@" in rest else rest
    try:
        u = urlsplit("//" + head)
        return u.hostname or "127.0.0.1", u.port or 5432
    except ValueError:
        return None, 0


def _postgres() -> DoctorCheck:
    host, port = _db_host_port(os.environ.get("DSA_DB_ADMIN_URL") or _DEFAULT_DB)
    if host is None:  # never echo the URL or any part of it: it holds the password
        return DoctorCheck("postgres", "fail", "DSA_DB_ADMIN_URL is malformed (percent-encode '/?#@' in the password)")
    try:
        socket.create_connection((host, port), timeout=3).close()
    except OSError as e:
        return DoctorCheck("postgres", "fail", f"{host}:{port} unreachable ({type(e).__name__})")
    return DoctorCheck("postgres", "ok", f"{host}:{port} accepts connections")


_CHECKS = {"python": _python, "home": _home, "engines": _engines, "docker": _docker, "postgres": _postgres}


def run_checks(only: Sequence[str] | None = None) -> list[DoctorCheck]:
    unknown = set(only or ()) - set(CHECK_NAMES)
    if unknown:
        raise ValueError(f"unknown check(s): {', '.join(sorted(unknown))}")
    return [_CHECKS[n]() for n in CHECK_NAMES if not only or n in only]


def _doctor(args: argparse.Namespace) -> int:
    checks = run_checks(args.only)
    if args.json:
        print(json.dumps([asdict(c) for c in checks]))
    else:
        for c in checks:
            print(f"{c.name:<9}{c.status:<6}{c.detail}")
    return 1 if any(c.status == "fail" for c in checks) else 0


def _load_commands(subparsers: argparse._SubParsersAction) -> None:
    """Import every ``ds_agents.cli_*`` module, in name order, and let it register its commands."""
    for module in sorted(pkgutil.iter_modules(ds_agents.__path__), key=lambda info: info.name):
        if module.name.startswith("cli_"):
            importlib.import_module(f"ds_agents.{module.name}").register(subparsers)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="dsa")
    ap.add_argument("--version", action="version", version=f"dsa {metadata.version('ds-agents')}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("doctor", help="check the local setup")
    d.add_argument("--json", action="store_true")
    d.add_argument("--only", nargs="+", choices=CHECK_NAMES, metavar="NAME")
    d.set_defaults(func=_doctor)
    _load_commands(sub)
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
