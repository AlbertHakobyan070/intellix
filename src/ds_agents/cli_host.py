"""``dsa host snapshot [--install] [--drives X: ...]`` (docs/contracts/M4a.md §8; ADR-0008 §1.3 f).

``--install`` copies ``host_snapshot.py`` to ``runtime/host/bin/host_snapshot.py`` (``Paths.host``) through a temporary file and
prints two labelled ``schtasks`` lines that register the task ``dsa-host-snapshot``, one for PowerShell (``--%`` stops its
parsing, so the ``\\"`` quoting reaches ``schtasks`` as cmd would pass it) and one for cmd; the owner runs one. The task has
``/it`` and no ``/ru`` or ``/np``: it runs only while the owner is signed in and stores no password; signed out, no reading is
taken, the snapshot goes stale and creates queue ``host_unknown`` (M4a Revision 15). Without ``--install`` it runs the installed
copy once, the way the task does (the base interpreter in isolated mode), and prints the reading. The base interpreter is
the venv's ``pyvenv.cfg`` ``home``. Exit 0 on success, 1 when nothing is installed or the reading is missing, the copy's own
exit code when it fails.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from ds_agents import host_snapshot
from ds_agents.config import paths

TASK = "dsa-host-snapshot"
RUN_TIMEOUT_S = 60
DEFAULT_DRIVES = ("A:", "C:", "G:")


def _base_dir() -> Path:
    """The folder of the base interpreter: ``home`` of the venv's ``pyvenv.cfg``, else the running interpreter's folder."""
    cfg = Path(sys.prefix) / "pyvenv.cfg"
    if cfg.is_file():
        for line in cfg.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip().lower() == "home" and value.strip():
                return Path(value.strip())
    return Path(sys.executable).parent


def _install(drives: list[str]) -> int:
    src = Path(host_snapshot.__file__)
    copy = paths().host / "bin" / "host_snapshot.py"
    copy.parent.mkdir(parents=True, exist_ok=True)
    tmp = copy.with_name(copy.name + ".tmp")
    tmp.write_bytes(src.read_bytes())
    os.replace(tmp, copy)
    command = f'\\"{_base_dir() / "pythonw.exe"}\\" -I -S \\"{copy}\\" --drives {" ".join(drives)}'
    print(f"installed {copy}")
    tail = f'/create /tn {TASK} /sc minute /mo 1 /it /tr "{command}"'
    print("register the task (once; run it as the signed-in owner):")
    print(f"PowerShell: schtasks --% {tail}")
    print(f"cmd: schtasks {tail}")
    return 0


def _run_once(drives: list[str]) -> int:
    copy = paths().host / "bin" / "host_snapshot.py"
    if not copy.is_file():
        print(f"dsa host snapshot: {copy} is not installed (run dsa host snapshot --install)", file=sys.stderr)
        return 1
    done = subprocess.run([str(_base_dir() / "python.exe"), "-I", "-S", str(copy), "--drives", *drives], timeout=RUN_TIMEOUT_S)
    if done.returncode != 0:
        print(f"dsa host snapshot: the writer exited {done.returncode}", file=sys.stderr)
        return done.returncode
    reading = copy.parent.parent / "host_snapshot.json"
    if not reading.is_file():
        print(f"dsa host snapshot: the writer exited 0 but {reading} is missing", file=sys.stderr)
        return 1
    print(reading.read_text(encoding="utf-8"))
    return 0


def _snapshot(args: argparse.Namespace) -> int:
    drives = list(args.drives)
    return _install(drives) if args.install else _run_once(drives)


def register(subparsers: argparse._SubParsersAction) -> None:
    host = subparsers.add_parser("host", help="the PC's host snapshot")
    sub = host.add_subparsers(dest="host_cmd", required=True)
    snap = sub.add_parser("snapshot", help="take one reading, or --install the writer")
    snap.add_argument("--install", action="store_true", help="copy the writer to runtime/host/bin and print the schtasks line")
    snap.add_argument("--drives", nargs="+", default=list(DEFAULT_DRIVES), metavar="X:")
    snap.set_defaults(func=_snapshot)
