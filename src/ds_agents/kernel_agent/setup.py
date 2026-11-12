"""The session's setup cell, as a pure function (docs/contracts/M4a.md §4.2; M4a-D9, D10, D15; W0a).

Contract:
- ``setup_code(seed, inputs, out_dir, show)`` returns the source of the cell that the agent runs first in every new session,
  before the caller's cell. It is pure and uses the standard library only (a test enforces it), so the agent and sandboxd
  both import it: sandboxd recomputes it for an answer that says ``started`` and refuses a different one (M4a §3.4).
- ``show`` is the mapping ``{"small_cell_n", "cell_chars", "max_rows", "max_n"}`` (``ShowLimits.model_dump()``): this module
  cannot import ``ds_agents`` models. ``max_n`` is a non-negative int, or None only when ``small_cell_n`` is 0 (M4a
  Revision 17). ``inputs`` is a sequence of ``(name, sha256)``; ``out_dir`` is
  ``/work/out/<boot_id>/<run_id>/<step_id>/<attempt>/<cell_id>``. Anything else raises ``ValueError``.
- The cell runs, in this order: (1) a ``sys.modules`` check, which raises ``KernelIsolationError`` for a module loaded from
  ``/work`` or ``/tmp``; (2) strips ``''``, ``/work`` and every entry under ``/work`` or ``/tmp`` from ``sys.path``;
  (3) imports ``dsa_kernel``, ``dsa_kernel.show`` and ``dsa_kernel.pii``; (4) ``os.chdir("/work")``; (5) sets ``DSA_SEED``,
  seeds ``random`` and NumPy's global generator and binds ``DSA_RNG``; (6) sets ``dsa_kernel.show``'s limits with
  ``dsa_kernel.show.set_limits(small_cell_n=..., cell_chars=..., max_rows=..., max_n=...)``; (7) sets ``DSA_INPUTS`` and
  ``DSA_OUT``;
  (8) makes ``out_dir`` exclusively, following no link: from a descriptor of ``/work``, each ``out_root`` component is made with
  ``os.mkdir(part, dir_fd=parent)`` (an existing one is kept) and opened with ``O_NOFOLLOW`` relative to its parent, then the
  last component is made with a bare ``os.mkdir`` that has no ``exist_ok``. Any ``OSError`` there is a ``KernelIsolationError``.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

__all__ = ["setup_code"]

_OUT_DIR = re.compile(r"^/work/((?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)+)([A-Za-z0-9_-]{1,64})$")
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")                      # the plan's NameStr
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SHOW_KEYS = ("small_cell_n", "cell_chars", "max_rows", "max_n")

_TEMPLATE = '''\
import os as _dsa_os
import posixpath as _dsa_posixpath
import sys as _dsa_sys


class KernelIsolationError(Exception):
    """The session cannot be isolated from what an earlier run left in /work or /tmp; no caller code ran."""


for _dsa_module in list(_dsa_sys.modules.values()):
    _dsa_vars = getattr(_dsa_module, "__dict__", None)
    _dsa_file = _dsa_vars.get("__file__") if isinstance(_dsa_vars, dict) else None
    if isinstance(_dsa_file, str):
        _dsa_file = _dsa_posixpath.abspath(_dsa_file)
        if _dsa_file in ("/work", "/tmp") or _dsa_file.startswith(("/work/", "/tmp/")):
            raise KernelIsolationError("a module was loaded from a writable path")

_dsa_sys.path[:] = [
    _dsa_entry for _dsa_entry in _dsa_sys.path
    if _dsa_entry not in ("", "/work", "/tmp") and not _dsa_entry.startswith(("/work/", "/tmp/"))
]

import dsa_kernel
import dsa_kernel.pii
import dsa_kernel.show

_dsa_os.chdir("/work")

DSA_SEED = {seed}
import random as _dsa_random

_dsa_random.seed(DSA_SEED)
try:
    import numpy as _dsa_numpy
except ImportError:
    _dsa_numpy = None
if _dsa_numpy is not None:
    _dsa_numpy.random.seed(DSA_SEED)
    DSA_RNG = _dsa_numpy.random.default_rng(DSA_SEED)

dsa_kernel.show.set_limits(small_cell_n={small_cell_n}, cell_chars={cell_chars}, max_rows={max_rows}, max_n={max_n})

from pathlib import Path as _DsaPath

DSA_INPUTS = {inputs}
DSA_OUT = _DsaPath({out_dir})


def _dsa_make_out_dir(parts, leaf):
    try:
        parent = _dsa_os.open("/work", _dsa_os.O_RDONLY | _dsa_os.O_DIRECTORY | _dsa_os.O_NOFOLLOW)
        try:
            for part in parts:
                try:
                    _dsa_os.mkdir(part, dir_fd=parent)
                except FileExistsError:
                    pass
                child = _dsa_os.open(part, _dsa_os.O_RDONLY | _dsa_os.O_DIRECTORY | _dsa_os.O_NOFOLLOW, dir_fd=parent)
                _dsa_os.close(parent)
                parent = child
            _dsa_os.mkdir(leaf, dir_fd=parent)
        finally:
            _dsa_os.close(parent)
    except OSError as error:
        raise KernelIsolationError("out_dir could not be made: " + (_dsa_os.strerror(error.errno or 0) or "OSError")) from None


_dsa_make_out_dir({parts}, {leaf})
del _dsa_make_out_dir, _dsa_module, _dsa_vars, _dsa_file, _dsa_posixpath, _dsa_os, _dsa_sys, _dsa_random, _dsa_numpy, _DsaPath
'''


def setup_code(seed: int, inputs: Sequence[tuple[str, str]], out_dir: str, show: Mapping[str, int | None]) -> str:
    """The setup cell's source for ``(seed, inputs, out_dir, show)``; see the module docstring. Pure and deterministic."""
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1:
        raise ValueError("seed must be an int in 0 .. 2**32 - 1")
    match = _OUT_DIR.fullmatch(out_dir) if isinstance(out_dir, str) else None
    if match is None or any(part in (".", "..") for part in out_dir.split("/")):
        raise ValueError(f"out_dir must be /work/<components>/<cell_id> with no '..': {out_dir!r}")
    parts = tuple(match.group(1).rstrip("/").split("/"))
    if set(show) != set(_SHOW_KEYS) or any(isinstance(v, bool) or not isinstance(v, int) or v < 0
                                            for k, v in show.items() if not (k == "max_n" and v is None)):
        raise ValueError(f"show must map exactly {_SHOW_KEYS} to non-negative ints (max_n may be None)")
    if show["max_n"] is None and show["small_cell_n"] != 0:
        raise ValueError("show's max_n is None only when small_cell_n is 0")
    pairs = []
    for name, sha in inputs:
        if not _NAME.fullmatch(name) or not _SHA256.fullmatch(sha):
            raise ValueError(f"an input is (name, sha256 hex): {(name, sha)!r}")
        pairs.append((name, sha))
    if len({name for name, _ in pairs}) != len(pairs):
        raise ValueError("input names must be unique")
    mapping = "{" + "".join(f"{name!r}: _DsaPath({'/data/in/' + sha!r}), " for name, sha in pairs).rstrip(", ") + "}"
    return _TEMPLATE.format(
        seed=seed, small_cell_n=show["small_cell_n"], cell_chars=show["cell_chars"], max_rows=show["max_rows"],
        max_n=show["max_n"], inputs=mapping, out_dir=repr(out_dir), parts=repr(parts), leaf=repr(match.group(2)))
