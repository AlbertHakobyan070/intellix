"""DBOS-only criteria 7-11 (contract §5.6, §6), built on the same Ctx, workers, recorder and detectors as criteria 1-6.

Scenarios on their own small plans use `_fixed`: every call takes the same wall-clock seconds at any time_scale.
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
import tempfile
import time

from harness.adapter import Ctx
from harness.criteria import _criterion
from harness.detect import double_charges
from harness.digest import digest_tree
from harness.plan import CallSpec, Plan, StepSpec

from .store import SCHEMA, app_version, migrate, sa_url

KILLED = -9


def _fixed(plan: Plan, ctx: Ctx, real_s: float) -> Plan:
    lat = real_s / ctx.time_scale
    return plan.model_copy(
        update={
            "steps": [
                s.model_copy(update={"calls": [c.model_copy(update={"latency_s": lat}) for c in s.calls]}) for s in plan.steps
            ]
        }
    )


def _wait(ctx: Ctx, pred, real_s: float, what: str) -> None:
    ctx.wait_until(pred, real_s / ctx.time_scale, what)


def _events(ctx: Ctx, rid: str, event: str, step: str | None = None) -> list:
    return [e for e in ctx.recorder.snapshot(rid).events if e.event == event and step in (None, e.step_id)]


def _complete(ctx: Ctx, rid: str, plan: Plan, real_s: float = 120) -> None:
    """Submit, approve a waiting gate, wait for success (a worker must already be running or started by the caller)."""
    ad = ctx.adapter
    _wait(ctx, lambda: ad.status(rid) in ("waiting", "succeeded"), real_s, "gate waiting or success")
    if ad.status(rid) == "waiting":
        ad.decide_gate(rid, "s4", "approve")
    _wait(ctx, lambda: ad.status(rid) == "succeeded", real_s, "run succeeded")


def _api() -> str:
    """The signatures this prototype relies on, read from the installed library (so they cannot drift from the code)."""
    from dbos import DBOS, DBOSClient, SetWorkflowID

    items = {
        "SetWorkflowID": SetWorkflowID.__init__,
        "DBOS.register_queue": DBOS.register_queue,
        "DBOSClient.enqueue": DBOSClient.enqueue,
        "DBOS.recv": DBOS.recv,
        "DBOS.send": DBOS.send,
        "DBOS.cancel_workflow": DBOS.cancel_workflow,
        "DBOS.fork_workflow": DBOS.fork_workflow,
        "DBOS.wait_first": DBOS.wait_first,
    }
    return "; ".join(f"{k}{str(inspect.signature(v)).replace('self, ', '')}" for k, v in items.items())


def _gate_plan(ctx: Ctx, timeout_s: int) -> Plan:
    """s4 gate (no upstream), then s6 and the s7 effect: the gate is the only thing the scenario waits for."""
    p = _fixed(ctx.plan, ctx, 0.3)
    steps = [p.step("s4").model_copy(update={"needs": []}), p.step("s6").model_copy(update={"needs": ["s4"]}), p.step("s7")]
    return p.model_copy(update={"gate_timeout_s": timeout_s, "steps": steps})


def _gate_leg(ctx: Ctx, tag: str, timeout_s: int, approve: bool) -> tuple[bool, str, dict]:
    """kill -9 the worker while the gate waits (KILL_AT=gate.waiting:1), leave the run dead a while, recover on a new worker."""
    for w in ctx.workers:  # a live worker of the previous leg would take this gate before the doomed one
        w.terminate()
    ad, rid = ctx.adapter, f"{ctx.run_id}-{tag}"
    ad.submit(rid, _gate_plan(ctx, timeout_s))
    rc = ctx.start_worker("gate.waiting:1").wait(ctx.slack_s)
    if rc != KILLED or len(_events(ctx, rid, "gate_waiting")) != 1:
        return (
            False,
            f"{tag}: worker exit {rc!r} (want SIGKILL) / gate_waiting events {len(_events(ctx, rid, 'gate_waiting'))}",
            {},
        )
    time.sleep(5 if approve else 10)  # nobody is alive: a non-durable timer would restart from zero below
    w2 = ctx.start_worker()
    gate_wf = f"{rid}:1:s4:1"
    if approve:
        _wait(
            ctx,
            lambda: (
                ad.sql("SELECT executor_id FROM dbos.workflow_status WHERE workflow_uuid = %s", (gate_wf,), sys=True)[0][0]
                == w2.worker_id
            ),
            60,
            f"{w2.worker_id} to recover the gate",
        )
        ad.decide_gate(rid, "s4", "approve")
        _wait(ctx, lambda: ad.status(rid) == "succeeded", 60, "run to succeed after approve")
        n = len(ctx.recorder.snapshot(rid).effects)
        return (
            n == 1,
            f"{tag}: gate survived SIGKILL, recovered by {w2.worker_id}, approve applied, effects {n}",
            {f"{tag}_effects": n},
        )
    _wait(ctx, lambda: _events(ctx, rid, "gate_resolved"), timeout_s + 15, "the durable timeout to resolve the gate")
    waited, resolved = _events(ctx, rid, "gate_waiting")[0].at, _events(ctx, rid, "gate_resolved")[0].at
    elapsed = (resolved - waited).total_seconds()
    gate = ad.sql(f"SELECT decision, reason FROM {SCHEMA}.gates WHERE gate_id = %s", (f"{rid}:1:s4",))[0]
    default = ad.sql(f"SELECT plan->'steps'->0->'gate'->>'default_on_timeout' FROM {SCHEMA}.runs WHERE run_id = %s", (rid,))[0][0]
    ok = (
        0.9 * timeout_s <= elapsed <= timeout_s + 10
        and gate == (default, "timeout")
        and ad.status(rid) == "cancelled"
        and not _events(ctx, rid, "started", "s6")
    )
    return (
        ok,
        (
            f"{tag}: gate resolved {elapsed:.1f}s after it began waiting (timer {timeout_s}s, worker dead for 10s of it); "
            f"applied default {gate[0]!r} by {gate[1]}"
        ),
        {f"{tag}_elapsed_s": round(elapsed, 2), f"{tag}_decision": str(gate[0])},
    )


@_criterion(7, "gate_survives_kill_and_24h_timeout")
def c7_gate_durable(ctx: Ctx) -> tuple[bool, str, dict]:
    full, short = ctx.plan.gate_timeout_s, 30
    real = round(full * ctx.time_scale)
    timer_real = f"real {full}" if real == full else f"scaled {full}x{ctx.time_scale:g}={real}"
    legs = [_gate_leg(ctx, "approve", short, True), _gate_leg(ctx, "short", short, False), _gate_leg(ctx, "real", real, False)]
    meas = {k: v for _, _, m in legs for k, v in m.items()}
    meas["timer_shortened"] = f"shortened {full}→{short}"
    meas["timer"] = f"real {full}" if real == full else f"shortened {full}→{short}"  # contract §6 values, exactly
    if real != full:
        meas["timer_scaled"] = timer_real
    # contract §6: pass only with the real full-length leg; a scaled timer cannot pass
    text = " | ".join(t for _, t, _ in legs) + f" | DBOS 3.4 API used: {_api()}"
    return all(ok for ok, _, _ in legs) and real == full, text, meas


def _dag_plan(ctx: Ctx) -> Plan:
    def step(i, needs, secs):
        return StepSpec(id=i, name=i, needs=needs, calls=[CallSpec(kind="tool", latency_s=secs / ctx.time_scale)])

    return Plan(
        plan_id="c8",
        gate_timeout_s=30,
        steps=[step("a", [], 6), step("b", [], 1), step("after_a", ["a"], 1), step("after_b", ["b"], 1)],
    )


def _run_dag(ctx: Ctx, rid: str, kill_at: str) -> tuple[list[str], str]:
    ad = ctx.adapter
    ad.submit_dag(rid, _dag_plan(ctx))
    w = ctx.start_worker(kill_at)
    if kill_at:
        if w.wait(120) != KILLED:
            raise RuntimeError("worker was not killed")
        w = ctx.start_worker()
    _wait(
        ctx,
        lambda: (
            ad.sql("SELECT status FROM dbos.workflow_status WHERE workflow_uuid = %s", (f"{rid}:dag",), sys=True)
            == [("SUCCESS",)]
        ),
        120,
        "dag_workflow to finish",
    )
    order = [r[0] for r in ad.sql(f"SELECT step_id FROM {SCHEMA}.dag_trace WHERE run_id = %s ORDER BY seq", (rid,))]
    return order, w.worker_id


@_criterion(8, "dynamic_dag_wait_first_replays")
def c8_wait_first(ctx: Ctx) -> tuple[bool, str, dict]:
    ad = ctx.adapter
    base, _ = _run_dag(ctx, f"{ctx.run_id}-base", "")
    ctx.workers[-1].terminate()
    killed, recovered_by = _run_dag(ctx, f"{ctx.run_id}-kill", "call.committed:3")
    steps = ad.client.list_workflow_steps(f"{ctx.run_id}-kill:dag")
    recorded = sum(1 for s in steps if s["function_name"] == "DBOS.waitFirst")
    workers = {r[0] for r in ad.sql(f"SELECT worker_id FROM {SCHEMA}.dag_trace WHERE run_id = %s", (f"{ctx.run_id}-kill",))}
    # b (1s) and its follower finish before a (6s); at recovery a is complete too, but wait_first replays its recorded answers
    ok = base == killed == ["b", "after_b", "a", "after_a"] and recorded == 4 and len(workers) == 2
    return (
        ok,
        (
            f"completion order without a crash {base}; after kill -9 at call.committed:3 and recovery on {recovered_by} "
            f"{killed}; "
            f"{recorded} DBOS.waitFirst steps recorded; trace written by {sorted(workers)}"
        ),
        {"wait_first_steps": recorded},
    )


@_criterion(9, "fork_reuses_by_hash")
def c9_fork(ctx: Ctx) -> tuple[bool, str, dict]:
    ad, plan = ctx.adapter, _fixed(ctx.plan, ctx, 0.5)
    ad.submit(ctx.run_id, plan)
    ctx.start_worker()
    _complete(ctx, ctx.run_id, plan)
    fork = f"{ctx.run_id}-fork"
    reused = ad.fork(ctx.run_id, fork, "s5")
    _wait(ctx, lambda: ad.status(fork) == "succeeded", 120, "the fork to succeed")
    rows = ctx.recorder.snapshot(fork)
    called = {c.step_id for c in rows.calls}
    written = {w.step_id for w in rows.writes}
    upstream = {s for s in reused if plan.step(s).calls}
    same = digest_tree(ctx.art_dir / ctx.run_id) == digest_tree(ctx.art_dir / fork)
    ok = bool(upstream) and not called & upstream and not written & upstream and {"s5", "s6"} <= called and same
    return (
        ok,
        (
            f"fork from s5 reused {sorted(reused)} by sha256 (calls rows for them: {sorted(called & upstream)}, writes: "
            f"{sorted(written & upstream)}); re-ran {sorted(called)}; artifact trees identical: {same}. "
            f"Our fork does not use DBOS.fork_workflow (it forks one workflow, not a plan)"
        ),
        {"reused_steps": len(reused), "rerun_steps": len(called)},
    )


@_criterion(10, "system_db_and_own_migrations_coexist")
def c10_migrations(ctx: Ctx) -> tuple[bool, str, dict]:
    ad, plan = ctx.adapter, _fixed(ctx.plan, ctx, 0.3)

    def wf():  # (workflow rows, DBOS schema version)
        return (
            ad.sql("SELECT count(*) FROM dbos.workflow_status", sys=True)[0][0],
            ad.sql("SELECT max(version) FROM dbos.dbos_migrations", sys=True)[0][0],
        )

    def mine():
        return [r[0] for r in ad.sql(f"SELECT version FROM {SCHEMA}.migrations ORDER BY 1")]

    v1 = app_version()
    ad.submit(f"{ctx.run_id}-a", plan)
    ctx.start_worker()
    _complete(ctx, f"{ctx.run_id}-a", plan)
    ctx.workers[-1].terminate()
    before, own_before = wf(), mine()
    own_after = migrate(ad.db)  # our migration 2, applied while DBOS is down
    v2 = v1 + ".1"
    os.environ["BAKEOFF_DBOS_APP_VERSION"] = v2  # inherited by the next worker and used by the client's enqueue
    try:
        ad.submit(f"{ctx.run_id}-b", plan)
        ctx.start_worker()
        _complete(ctx, f"{ctx.run_id}-b", plan)
    finally:
        os.environ.pop("BAKEOFF_DBOS_APP_VERSION", None)
    after = wf()
    versions = dict(
        ad.sql(
            "SELECT workflow_uuid, application_version FROM dbos.workflow_status WHERE workflow_uuid LIKE %s",
            (f"{ctx.run_id}-%:reconcile:1",),
            sys=True,
        )
    )
    stray = (
        ad.sql("SELECT count(*) FROM information_schema.schemata WHERE schema_name = 'dbos'")[0][0],
        ad.sql(f"SELECT count(*) FROM information_schema.schemata WHERE schema_name = '{SCHEMA}'", sys=True)[0][0],
    )
    lib = _library_upgrade(ctx)
    ok = (
        own_before == [1]
        and own_after == [1, 2]
        and after[1] == before[1]
        and after[0] > before[0]
        and set(versions.values()) == {v1, v2}
        and stray == (0, 0)
        and lib["ok"]
    )
    return (
        ok,
        (
            f"our migrations {own_before}->{own_after}; DBOS schema version {before[1]}->{after[1]} "
            f"(unchanged by our migration or an "
            f"app-version change {v1}->{v2}); workflow rows {before[0]}->{after[0]}, versions "
            f"{sorted(versions.values())}; schemas "
            f"leaked across databases {stray}; library upgrade: {lib['text']}"
        ),
        {"dbos_schema_version": after[1], "own_migrations": len(own_after)},
    )


def _library_upgrade(ctx: Ctx) -> dict:
    """A workflow written under the previous DBOS release (3.3.0, scratch DB) is readable once the installed one migrates."""
    import psycopg
    from dbos import DBOSClient
    from psycopg.conninfo import make_conninfo

    ad, admin = ctx.adapter, os.environ["DSA_BAKEOFF_DB_URL"]
    with psycopg.connect(admin, autocommit=True) as a:
        a.execute('DROP DATABASE IF EXISTS "dsa_bakeoff_dbos_sys_c10" WITH (FORCE)')
        a.execute('CREATE DATABASE "dsa_bakeoff_dbos_sys_c10"')
    scratch = make_conninfo(admin, dbname="dsa_bakeoff_dbos_sys_c10")
    old = tempfile.mkdtemp(prefix="dbos-old-")
    subprocess.run([sys.executable, "-m", "uv", "pip", "install", "--quiet", "--target", old, "dbos==3.3.0"], check=True)
    prog = (
        "import os, dbos\nfrom dbos import DBOS\n"
        "DBOS(config={'name': 'probe', 'system_database_url': os.environ['U'], 'log_level': 'WARNING'})\n"
        "@DBOS.workflow()\ndef hello(): return 41\n"
        "DBOS.launch()\nfrom dbos import SetWorkflowID\nwith SetWorkflowID('c10-old'): hello()\n"
        "print(dbos.__file__)\nDBOS.destroy()\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", prog],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "U": sa_url(scratch), "PYTHONPATH": old},
    ).stdout.strip()

    def version():
        with psycopg.connect(scratch, autocommit=True) as c:
            return c.execute("SELECT max(version) FROM dbos.dbos_migrations").fetchone()[0]

    v_old = version()
    env = {
        **os.environ,
        **ad.env,
        "BAKEOFF_DBOS_SYS_URL": scratch,
        "BAKEOFF_WORKER_ID": "c10",
        "BAKEOFF_TIME_SCALE": str(ctx.time_scale),
    }
    subprocess.run(ad.worker_argv() + ["--exit-after-launch"], check=True, env=env, capture_output=True)
    v_new = version()
    got = DBOSClient(system_database_url=sa_url(scratch)).retrieve_workflow("c10-old").get_result()
    return {
        "ok": old in out and v_new >= v_old and got == 41,
        "text": f"3.3.0 schema v{v_old} -> installed release v{v_new}, old workflow output {got}",
    }


@_criterion(11, "recovery_by_another_executor")
def c11_other_executor(ctx: Ctx) -> tuple[bool, str, dict]:
    ad, plan = ctx.adapter, _fixed(ctx.plan, ctx, 0.5)
    ad.submit(ctx.run_id, plan)
    w1 = ctx.start_worker("call.committed:2")
    if w1.wait(120) != KILLED:
        return False, f"{w1.worker_id} was not killed", {}
    pending = [
        r[0]
        for r in ad.sql(
            "SELECT workflow_uuid FROM dbos.workflow_status WHERE status = 'PENDING' AND executor_id = %s "
            "AND workflow_uuid LIKE %s",
            (w1.worker_id, f"{ctx.run_id}:%"),
            sys=True,
        )
    ]
    w2 = ctx.start_worker()  # a different executor id; w1's advisory lock is gone with its process
    _complete(ctx, ctx.run_id, plan)
    moved = [
        r[0]
        for r in ad.sql(
            "SELECT workflow_uuid FROM dbos.workflow_status WHERE status = 'SUCCESS' AND executor_id = %s "
            "AND workflow_uuid = ANY(%s)",
            (w2.worker_id, pending),
            sys=True,
        )
    ]
    dc = double_charges(ctx.rows().ledger)
    ok = bool(pending) and set(moved) == set(pending) and not dc
    return (
        ok,
        (
            f"{w1.worker_id} killed with {len(pending)} in-flight workflows {sorted(pending)}; "
            f"{w2.worker_id} (another executor id) "
            f"completed {len(moved)} of them; double charges {dc}"
        ),
        {"inflight": len(pending), "recovered": len(moved)},
    )


EXTRA = {7: c7_gate_durable, 8: c8_wait_first, 9: c9_fork, 10: c10_migrations, 11: c11_other_executor}
