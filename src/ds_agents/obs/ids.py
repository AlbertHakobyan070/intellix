"""Trace and span ids (docs/contracts/M8.md section 5.1, M8-D24).

Contract: these functions mirror the SQL of `core.append_event` in migration 0080 byte for byte (a `pg` test appends one
event of each branch and compares). `trace_id` is `left(hex(sha256("dsa:trace:" + run_id)), 32)`; `span_id` is
`left(hex(sha256(material)), 16)` with the material chosen in the SQL's CASE order: an `llm.call` its own span, a
`tool.call`/`tool.result`/`tool.refused` with step, attempt and call_seq its tool span, any event with step and attempt its
step span, every other event the run span. An all-zero id is invalid in OpenTelemetry: it raises `ValueError`.

Pure: no I/O."""
from __future__ import annotations

import hashlib

__all__ = ["span_id", "trace_id"]

_TOOL_KINDS = frozenset({"tool.call", "tool.result", "tool.refused"})


def _hex(material: str, width: int) -> str:
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:width]
    if int(digest, 16) == 0:
        raise ValueError(f"the id of {material!r} is all zeros, which OpenTelemetry treats as invalid")
    return digest


def trace_id(run_id: str) -> str:
    return _hex("dsa:trace:" + run_id, 32)


def span_id(run_id: str, *, kind: str, seq: int, step_id: str | None, attempt: int | None, call_seq: int | None) -> str:
    if kind == "llm.call":
        material = f"dsa:span:llm:{run_id}:{seq}"
    elif kind in _TOOL_KINDS and step_id is not None and attempt is not None and call_seq is not None:
        material = f"dsa:span:tool:{run_id}:{step_id}:{attempt}:{call_seq}"
    elif step_id is not None and attempt is not None:
        material = f"dsa:span:step:{run_id}:{step_id}:{attempt}"
    else:
        material = f"dsa:span:run:{run_id}"
    return _hex(material, 16)
