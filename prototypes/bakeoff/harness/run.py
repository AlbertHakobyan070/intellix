"""Bake-off runner (contract §5.7).

    python -m harness.run --proto {dbos,langgraph,reconciler} [--criteria 1,2,...] [--time-scale 1.0] [--out FILE]

Resets dsa_bakeoff (+ dsa_bakeoff_dbos_sys; the reconciler uses dsa_bakeoff_reconciler alone), runs each criterion on a
fresh run id with real worker subprocesses, closes the drives of dead workers, writes per-criterion logs and the results file.
Exit 0 iff the results file was written (a failed criterion is a result, not an error).
Needs DSA_BAKEOFF_DB_URL, host as seen from the runner: an admin-capable URL for dbos and langgraph (they create databases);
for the reconciler a CREATEDB-only role, and a superuser URL is refused (review M0 #26).
"""
from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import importlib.util
import itertools
import json
import os
import platform
import shutil
import socket
import subprocess
import tempfile
import traceback
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import db
from .adapter import Ctx
from .criteria import SHARED
from .plan import load_plan
from .recorder import PgRecorder
from .results import BakeoffResult, CriterionResult, LocCount

ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "prototypes" / "bakeoff" / "results"
# the distribution whose version is recorded; the reconciler has no substrate library, only psycopg
DIST = {"dbos": "dbos", "langgraph": "langgraph", "reconciler": "psycopg"}
# criteria a prototype does not run, recorded as "n/a" rows: proto -> {criterion id: (name, evidence)}
NOT_APPLICABLE: dict[str, dict[int, tuple[str, str]]] = {
    "langgraph": dict.fromkeys(range(7, 12), ("dbos_only", "DBOS-only criterion")),
    "reconciler": {10: ("dbos_system_db_only",
                        "DBOS system-database coexistence; the reconciler has no system database (ADR-0001)")},
}
# db.reset arguments where the defaults do not apply: the reconciler has its own database and no DBOS system database
DATABASES: dict[str, dict[str, str | None]] = {"reconciler": {"bakeoff_db": db.RECONCILER_DB, "dbos_sys_db": None}}
CREATEDB_ONLY = {"reconciler"}   # protos whose runner must hold a CREATEDB-only role, never a superuser URL (review M0 #26)


class ProcWorker:
    """A worker subprocess; when its exit is observed, its open `drives` rows are closed."""

    def __init__(self, proc: subprocess.Popen, worker_id: str, recorder: PgRecorder):
        self.proc, self.worker_id, self._rec, self._closed = proc, worker_id, recorder, False

    def _observed(self, rc: int | None) -> int | None:
        if rc is not None and not self._closed:
            self._rec.close_drives(self.worker_id)
            self._closed = True
        return rc

    def poll(self) -> int | None:
        return self._observed(self.proc.poll())

    def wait(self, timeout_s: float) -> int | None:
        try:
            return self._observed(self.proc.wait(timeout_s))
        except subprocess.TimeoutExpired:
            return None

    def terminate(self) -> None:
        if self.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._observed(self.proc.returncode)


LOC_SCRIPT = ROOT / "scripts" / "loc.py"
# contract §8: DBOS-only criteria 7-11 are not platform code, so they do not count against DBOS in decide(); the reconciler's
# criteria.py (its ported 7-9 and 11 and its extra c6 scenario) is test code in the same way
LOC_SKIP = {"prototypes/bakeoff/proto_dbos": ("criteria.py",), "prototypes/bakeoff/proto_reconciler": ("criteria.py",)}


def _load_loc(path: str) -> LocCount:
    spec = importlib.util.spec_from_file_location("bakeoff_loc", LOC_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    skip = LOC_SKIP.get(path, ())
    with tempfile.TemporaryDirectory(prefix="bakeoff-loc-") as tmp:
        root = Path(tmp) / "src"
        shutil.copytree(ROOT / path, root, ignore=lambda d, names: [n for n in names if Path(d) == ROOT / path and n in skip])
        files, loc = mod.count(root)
    return LocCount(path=path, files=files, loc=loc)


def make_spawn(adapter: Any, env: dict[str, str], recorder: Any, log: Any, cid: int) -> Callable[[str], ProcWorker]:
    """Worker factory of one criterion. Ids are unique across the invocation (`c{cid}-w{n}`): a DBOS executor id
    that is reused would recover the PENDING workflows an earlier, failed criterion left behind."""
    ids = itertools.count(1)

    def spawn(kill_at: str) -> ProcWorker:
        wid = f"c{cid}-w{next(ids)}"
        proc_env = {**os.environ, **env, "BAKEOFF_WORKER_ID": wid, "BAKEOFF_KILL_AT": kill_at}
        proc = subprocess.Popen(adapter.worker_argv(), env=proc_env, stdout=log, stderr=subprocess.STDOUT)
        return ProcWorker(proc, wid, recorder)
    return spawn


def _fail(cid: int, name: str, evidence: str) -> CriterionResult:
    return CriterionResult(id=cid, name=name, status="fail", evidence=evidence)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harness.run")
    ap.add_argument("--proto", required=True, choices=["dbos", "langgraph", "reconciler"])
    ap.add_argument("--criteria", default="", help="comma-separated ids; default all 1..11")
    ap.add_argument("--time-scale", type=float, default=1.0)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    selected = {int(x) for x in args.criteria.split(",") if x} or set(range(1, 12))
    out = args.out or RESULTS / f"{args.proto}.json"
    admin_url = os.environ["DSA_BAKEOFF_DB_URL"]
    if args.proto in CREATEDB_ONLY:  # a PermissionError ends the run: nothing is reset or run on a superuser URL
        db.require_createdb_only(admin_url)

    adapter = importlib.import_module(f"proto_{args.proto}.adapter").ADAPTER
    plan = load_plan()
    started = datetime.now(UTC)
    bakeoff_url, sys_url = db.reset(admin_url, **DATABASES.get(args.proto, {}))
    art_root = Path(tempfile.mkdtemp(prefix="bakeoff-art-"))
    env = {"BAKEOFF_DB_URL": bakeoff_url, "BAKEOFF_DBOS_SYS_URL": sys_url, "BAKEOFF_TIME_SCALE": str(args.time_scale),
           "BAKEOFF_ART_DIR": str(art_root)}
    adapter.setup(env)
    recorder = PgRecorder(bakeoff_url, art_root)
    criteria = {**SHARED, **adapter.extra_criteria()}
    log_dir = RESULTS / "logs" / args.proto
    log_dir.mkdir(parents=True, exist_ok=True)

    results: list[CriterionResult] = []
    for cid in range(1, 12):
        if cid not in selected:
            results.append(CriterionResult(id=cid, name="not_selected", status="n/a", evidence="not selected by --criteria"))
            continue
        if na := NOT_APPLICABLE.get(args.proto, {}).get(cid):
            results.append(CriterionResult(id=cid, name=na[0], status="n/a", evidence=na[1]))
            continue
        if cid not in criteria:
            results.append(_fail(cid, "missing", f"adapter provides no implementation of criterion {cid}"))
            continue
        log_path = log_dir / f"c{cid}.log"
        with log_path.open("w", encoding="utf-8") as log:
            spawn = make_spawn(adapter, env, recorder, log, cid)
            ctx = Ctx(adapter, plan, f"{args.proto}-c{cid}-{uuid.uuid4().hex[:8]}", art_root, args.time_scale, recorder, spawn)
            try:
                res = criteria[cid](ctx)
            except Exception as e:  # a crashing criterion is a failed criterion with its traceback in the log
                log.write(traceback.format_exc())
                res = _fail(cid, getattr(criteria[cid], "__name__", f"c{cid}"), f"raised {type(e).__name__}: {e}")
            finally:
                ctx.close()
                if args.proto == "dbos":  # a live reaper would recover dead workers' leftovers in the next criterion
                    db.cancel_pending(sys_url)
            log.write("\n== result ==\n" + res.model_dump_json(indent=2) + "\n")
        results.append(res.model_copy(update={"log": log_path.relative_to(ROOT).as_posix()}))

    versions = {"python": platform.python_version(), DIST[args.proto]: importlib.metadata.version(DIST[args.proto]),
                "postgres_image_digest": os.environ.get("BAKEOFF_PG_IMAGE_DIGEST", "unrecorded"),
                "runner_image_digest": os.environ.get("BAKEOFF_RUNNER_IMAGE_DIGEST", "unrecorded")}
    result = BakeoffResult(proto=args.proto, versions=versions, host=socket.gethostname(), time_scale=args.time_scale,
                           started_at=started, finished_at=datetime.now(UTC),
                           loc=_load_loc(f"prototypes/bakeoff/proto_{args.proto}"), criteria=results)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(json.loads(result.model_dump_json()), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
