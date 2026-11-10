"""`build_notebook`: the authoritative notebook of a step's cells (docs/contracts/M4b.md section 6.1; M4-5).

Contract:
- `build_notebook(cells)` is pure: nbformat v4.5, serialised with `jcs` (RFC 8785, key-sorted), so the same journal always gives
  the same bytes and the same sha256. `jcs` output is valid JSON, which nbformat reads back and validates.
- A `CellRecord` is one `sandbox.exec` or `profiler.profile` call: its code (the journaled request's `args.code`, or the
  profiler body's `data.code`) and the response's fields, `setup_code` included. Besides the fields section 6.1 names it carries
  `run_id`, `revision` and `inputs`, because the notebook's own metadata needs them and the function takes nothing else; the
  notebook's metadata is its first cell's.
- For each record in call order: when `setup_code` is set, a code cell with it (metadata `{"dsa": {"setup": true, step_id,
  attempt, call_seq, seed, image_digest}}`), then the call's code cell (its masked `outputs`, its `execution_count`, metadata
  `{"dsa": {step_id, attempt, call_seq, cell_id, seed, image_digest, kernel_seq, profile}}`). A `kernel_recreated` session thus
  gets its second setup cell where it ran.
- Every cell has an `id` (never nbformat's random one): `dsa-<attempt>-<call_seq>` and `dsa-<attempt>-<call_seq>-setup`, which
  match nbformat's `^[a-zA-Z0-9-_]+$` in 1-64 characters.
- The notebook metadata is `{"dsa": {run_id, revision, step_id, attempt, inputs: [[name, sha256], ...]}, "kernelspec": {name,
  display_name, language}, "language_info": {name}}`: nbformat 4.5's schema requires `kernelspec`'s `name` and `display_name` and
  `language_info`'s `name`.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ds_agents.plan.canonical import jcs

__all__ = ["CellRecord", "build_notebook"]

_KERNELSPEC = {"name": "python3", "display_name": "Python 3", "language": "python"}


@dataclass(frozen=True)
class CellRecord:
    run_id: str
    revision: int
    step_id: str
    attempt: int
    call_seq: int
    cell_id: str                                  # the call's call_key
    seed: int
    image_digest: str
    kernel_seq: int | None
    profile: str
    inputs: tuple[tuple[str, str], ...]           # (name, sha256) the call ran on
    code: str
    outputs: tuple[dict[str, Any], ...]           # the response's masked nbformat v4 outputs
    execution_count: int | None
    setup_code: str | None = None                 # set exactly when the call started a fresh session


def _cell(cell_id: str, source: str, metadata: dict[str, Any], outputs: Sequence[dict[str, Any]],
          execution_count: int | None) -> dict[str, Any]:
    return {"cell_type": "code", "id": cell_id, "metadata": {"dsa": metadata}, "source": source,
            "outputs": [dict(o) for o in outputs], "execution_count": execution_count}


def build_notebook(cells: Sequence[CellRecord]) -> bytes:
    if not cells:
        raise ValueError("a notebook needs at least one cell")
    first = cells[0]
    out: list[dict[str, Any]] = []
    for r in cells:
        stem = f"dsa-{r.attempt}-{r.call_seq}"
        if r.setup_code is not None:
            out.append(_cell(f"{stem}-setup", r.setup_code,
                             {"setup": True, "step_id": r.step_id, "attempt": r.attempt, "call_seq": r.call_seq, "seed": r.seed,
                              "image_digest": r.image_digest}, (), None))
        out.append(_cell(stem, r.code,
                         {"step_id": r.step_id, "attempt": r.attempt, "call_seq": r.call_seq, "cell_id": r.cell_id,
                          "seed": r.seed, "image_digest": r.image_digest, "kernel_seq": r.kernel_seq, "profile": r.profile},
                         r.outputs, r.execution_count))
    notebook = {"nbformat": 4, "nbformat_minor": 5, "cells": out,
                "metadata": {"dsa": {"run_id": first.run_id, "revision": first.revision, "step_id": first.step_id,
                                     "attempt": first.attempt, "inputs": [list(i) for i in first.inputs]},
                             "kernelspec": dict(_KERNELSPEC), "language_info": {"name": "python"}}}
    return jcs(notebook)
