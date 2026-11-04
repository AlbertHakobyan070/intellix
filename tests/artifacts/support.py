"""Helpers of the artifact tests (M1-3) that need neither PostgreSQL nor psycopg: hashes, aliases, locations and links.

Kept free of third-party imports other than pytest, so the CAS tests also run in a bare interpreter (a Linux container with
pytest only), which is where the symlink, FIFO and device cases are exercised from a Windows checkout.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT = "demo"
STEP = "stats.ab_test.profile"
PARQUET = "application/vnd.apache.parquet"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cas_location(digest: str) -> str:
    """Where `LocalStore` says a CAS blob is, relative to the CAS root (docs/contracts/M1.md §6.4)."""
    return f"sha256/{digest[0:2]}/{digest[2:4]}/{digest}"


def run_id(n: int = 1) -> str:
    """A run id of the right shape (`run_` + 26 Crockford characters; digits are in the alphabet)."""
    return f"run_{n:026d}"


def step_alias(run: str, name: str = "profile", step: str = STEP, project: str = PROJECT) -> str:
    return f"art://{project}/{run}/{step}/{name}"


def run_alias(run: str, name: str = "dataset", project: str = PROJECT) -> str:
    return f"art://{project}/{run}/_run/{name}"


def write_lake(lake_root: Path, project: str, data: bytes, *, layer: str = "silver",
               table: str = "events") -> tuple[Path, str, str]:
    """A lake file `<project>/<layer>/<table>/<hex>.parquet` holding `data`: (its path, its location, its sha256)."""
    digest = sha(data)
    path = lake_root / project / layer / table / f"{digest}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path, f"{project}/{layer}/{table}/{digest}.parquet", digest


def lake_args(run: str, location: str, *, name: str = "events", **override) -> dict:
    """The keyword arguments of `register_lake` for `location`, as a step output of `run` (revision 1, attempt 1)."""
    arguments = {"location": location, "alias": step_alias(run, name=name), "kind": "table.parquet", "media_type": PARQUET,
                 "revision": 1, "attempt": 1}
    arguments.update(override)
    return arguments


def swap_for_link_during_lstat(monkeypatch, src: Path, directory: Path, target: Path) -> list[bool]:
    """When `os.lstat` first looks at `src`, replace `directory` (a parent of `src`) by a link to `target`: where a rename loop in
    a step's sandbox lands, after the parents were found to be real directories and before `open_source` opens the file
    (docs/contracts/M1.md §6.2). The returned list is empty until the swap has happened."""
    real_lstat = os.lstat
    swapped: list[bool] = []

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == str(src) and not swapped:
            swapped.append(True)
            directory.rename(directory.with_name(directory.name + ".moved"))
            os.symlink(target, directory, target_is_directory=True)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return swapped


def make_link(link: Path, target: Path) -> None:
    """A symbolic link at `link` to `target`. On Windows without the privilege a directory gets a junction (which `realpath`
    resolves like a link) and a file skips the test: the Linux runs (CI, the image) cover file links."""
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except OSError as error:
        if sys.platform != "win32":
            raise
        if not target.is_dir():
            pytest.skip(f"cannot make a file symlink here: {error}")
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
        if made.returncode != 0:
            pytest.skip(f"cannot make a junction here: {made.stdout.strip()} {made.stderr.strip()}")
