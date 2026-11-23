"""The kernel-side check runner (docs/contracts/M5b.md §3 step 3, M5b-D2 and D3).

Runs in the ``<run>:<step>:<attempt>:checks`` session, where the host's bootstrap cell is exactly
``import dsa_kernel.checks as _c; _c.run_input('dsa_checks_payload')``, so no value is ever spliced into code.

Contract
--------
* Standard library only at import time. ``pandas`` (and ``pyarrow`` for parquet) are imported lazily inside the dataset loader.
  Never imports ``ds_agents``, ``pickle`` or ``joblib``, and never calls ``read_pickle``.
* The payload (an input named ``dsa_checks_payload``) is UTF-8 JSON, parsed strictly (NaN, Infinity and -Infinity are refused)::

      {"schema_v": 1, "checks": [{"check_id": str, "module": str, "function": str, "source": str,
                                  "kwargs": {name: JSON}, "datasets": {name: {"input": str, "kind": str}}}]}

  ``kwargs`` arrive already composed by the host; each check is called as ``fn(**kwargs, **frames)``. A frame is read by its
  ``kind`` and the staged file's first four bytes, as the profiler reads a table (M5b Revision 11 A4): ``table.parquet`` with
  ``PAR1`` reads through pyarrow, any other head is ``dataset_media_type``; ``dataset.tabular`` with ``PAR1`` reads through
  pyarrow, else ``pandas.read_csv``; any other kind is ``dataset_media_type``. A structural violation
  raises ``ChecksPayloadError`` (its message names the field, never a value); nothing is written and no line is returned, so the
  host reads ``checks_output_invalid``.
* Each entry yields one result shaped like ``CheckResult`` (check_id, status, message, details, citation), in payload order.
  A failure to run is ``status="error"`` with ``message`` one of the codes ``dataset_missing``, ``dataset_media_type``,
  ``kwargs_collide``, ``check_wall_exceeded``, ``check_result_invalid``, or the exception's type name (never its text).
* ``<DSA_OUT>/checks.json`` is created with mode ``xb`` (a reused session fails loudly with ``FileExistsError``) and holds
  ``{"schema_v": 1, "results": [...]}`` in canonical form. The one stdout line is ``DSA_CHECKS `` plus
  ``{"results": [{"check_id", "status"}...], "sha256": <of the file bytes>}``: messages and details never reach the line.
* A check's own stdout and stderr are discarded, so it can neither forge nor leak a line.

Residuals
---------
* ``math.verify``'s ``signal.alarm`` (skills/math.verify/checks/verify.py:772-778) cancels the wall timer; the round's
  ``timeout_s`` still bounds it.
* The parquet branch is proven only live (no pyarrow in the unit-test venv or in dsa/test).
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import re
import signal
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager as ContextManager
from pathlib import Path
from typing import Any

CHECK_WALL_S = 120
LINE_PREFIX = "DSA_CHECKS "
RESULTS_NAME = "checks.json"
PAYLOAD_INPUT = "dsa_checks_payload"

_CHECK_ID = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
_MODULE = re.compile(r"^[a-z][a-z0-9_]*$")
_FUNCTION = re.compile(r"^[a-z_][a-z0-9_]*$")
_KEYS = {"check_id", "module", "function", "source", "kwargs", "datasets"}
_RESULT_KEYS = {"check_id", "status", "message", "details", "citation"}
_STATUS = {"pass", "warn", "fail", "error"}


class ChecksPayloadError(Exception):
    """The payload is structurally invalid; the message names the field, never a value."""


class CheckWallExceeded(BaseException):
    """BaseException so a check's own ``except Exception`` cannot swallow the wall timer."""


class _CodeError(Exception):
    """An error with one of the documented codes, turned into an ``error`` result."""


def wall_limit(seconds: float) -> ContextManager[None]:
    """Raise ``CheckWallExceeded`` in the main thread after ``seconds``; restore the handler and cancel the timer on exit."""
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        raise RuntimeError("wall_limit needs SIGALRM and the main thread")

    @contextlib.contextmanager
    def manager():
        def fire(signum, frame):
            raise CheckWallExceeded

        previous = signal.signal(signal.SIGALRM, fire)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    return manager()


def _refuse_constant(token: str) -> Any:
    raise ChecksPayloadError("payload: non-finite number")


def _parse(payload: bytes) -> list[dict[str, Any]]:
    try:
        doc = json.loads(payload.decode("utf-8"), parse_constant=_refuse_constant)
    except ChecksPayloadError:
        raise
    except ValueError:
        raise ChecksPayloadError("payload: not JSON") from None
    if (not isinstance(doc, dict) or set(doc) != {"schema_v", "checks"}
            or type(doc["schema_v"]) is not int or doc["schema_v"] != 1):
        raise ChecksPayloadError("payload: schema_v or keys")
    if not isinstance(doc["checks"], list):
        raise ChecksPayloadError("checks: not a list")
    for e in doc["checks"]:
        if not isinstance(e, dict) or set(e) != _KEYS:
            raise ChecksPayloadError("checks[]: keys")
        for field, pattern in (("check_id", _CHECK_ID), ("module", _MODULE), ("function", _FUNCTION)):
            if not isinstance(e[field], str) or not pattern.fullmatch(e[field]):
                raise ChecksPayloadError(f"checks[].{field}: malformed")
        if not isinstance(e["source"], str):
            raise ChecksPayloadError("checks[].source: not a string")
        for field in ("kwargs", "datasets"):
            if not isinstance(e[field], dict) or not all(isinstance(k, str) for k in e[field]):
                raise ChecksPayloadError(f"checks[].{field}: not an object")
        for spec in e["datasets"].values():
            if (not isinstance(spec, dict) or set(spec) != {"input", "kind"}
                    or not all(isinstance(v, str) for v in spec.values())):
                raise ChecksPayloadError("checks[].datasets: malformed")
    return doc["checks"]


def _load_dataset(spec: Mapping[str, str], inputs: Mapping[str, Path]) -> Any:
    name = spec["input"]
    if name == PAYLOAD_INPUT or name not in inputs:
        raise _CodeError("dataset_missing")
    kind, path = spec["kind"], Path(inputs[name])
    if kind not in ("table.parquet", "dataset.tabular"):
        raise _CodeError("dataset_media_type")
    with open(path, "rb") as f:
        parquet = f.read(4) == b"PAR1"
    if kind == "table.parquet" and not parquet:
        raise _CodeError("dataset_media_type")
    import pandas
    if not parquet:
        return pandas.read_csv(path)
    import pyarrow.parquet
    return pyarrow.parquet.read_table(path).to_pandas()


def _dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _validated(ret: Any, check_id: str) -> dict[str, Any]:
    ok = (isinstance(ret, dict) and set(ret) <= _RESULT_KEYS and {"check_id", "status", "message"} <= set(ret)
          and ret["check_id"] == check_id and isinstance(ret["status"], str) and ret["status"] in _STATUS
          and isinstance(ret["message"], str) and len(ret["message"]) <= 300
          and isinstance(ret.get("details", {}), dict) and all(isinstance(k, str) for k in ret.get("details", {}))
          and isinstance(ret.get("citation", ""), str))
    if ok:
        out = {"check_id": check_id, "status": ret["status"], "message": ret["message"],
               "details": ret.get("details", {}), "citation": ret.get("citation", "")}
        try:
            _dumps(out)
        except (TypeError, ValueError, RecursionError):
            ok = False
    if not ok:
        raise _CodeError("check_result_invalid")
    return out


def _error(check_id: str, message: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": "error", "message": message, "details": {}, "citation": ""}


def _run_one(i: int, e: dict[str, Any], tmp: Path, inputs: Mapping[str, Path], limit: Callable[[float], ContextManager],
             wall_s: float) -> dict[str, Any]:
    path = tmp / f"_dsa_check_{i}.py"
    path.write_text(e["source"], encoding="utf-8")
    name = f"_dsa_check_{i}"
    guard = limit(wall_s)  # a host that cannot enforce the wall raises RuntimeError out of run_payload, not as a check error
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        if set(e["datasets"]) & set(e["kwargs"]):
            raise _CodeError("kwargs_collide")
        frames = {k: _load_dataset(v, inputs) for k, v in e["datasets"].items()}
        sink = io.StringIO()
        with guard, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            spec.loader.exec_module(module)
            ret = getattr(module, e["function"])(**e["kwargs"], **frames)
        return _validated(ret, e["check_id"])
    except CheckWallExceeded:
        return _error(e["check_id"], "check_wall_exceeded")
    except _CodeError as c:
        return _error(e["check_id"], str(c))
    except (Exception, SystemExit) as x:
        return _error(e["check_id"], type(x).__name__)
    finally:
        sys.modules.pop(name, None)


def run_payload(payload: bytes, out_dir: Path, *, inputs: Mapping[str, Path], limit: Callable[[float], ContextManager],
                wall_s: float = CHECK_WALL_S) -> str:
    """Run every entry, write ``checks.json`` into ``out_dir`` and return the one line (not printed)."""
    entries = _parse(payload)
    with tempfile.TemporaryDirectory() as tmp:
        results = [_run_one(i, e, Path(tmp), inputs, limit, wall_s) for i, e in enumerate(entries)]
    data = _dumps({"schema_v": 1, "results": results}).encode()
    with open(Path(out_dir) / RESULTS_NAME, "xb") as f:
        f.write(data)
    return LINE_PREFIX + _dumps({"results": [{"check_id": r["check_id"], "status": r["status"]} for r in results],
                                 "sha256": hashlib.sha256(data).hexdigest()})


def run_input(name: str) -> None:
    """Run the payload bound to input ``name`` in the calling cell's namespace and print the line once."""
    g = sys._getframe(1).f_globals
    print(run_payload(Path(g["DSA_INPUTS"][name]).read_bytes(), Path(g["DSA_OUT"]), inputs=g["DSA_INPUTS"], limit=wall_limit))
