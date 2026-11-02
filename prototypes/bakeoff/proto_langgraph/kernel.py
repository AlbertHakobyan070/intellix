"""LangGraph 1.2.19 kernel for the bake-off: `schedule -> Send(execute_step) -> schedule` (TRD, prototype A).

Plans and gate decisions are data in Postgres schema `langgraph` (tables `runs`, `decisions`, `once`); the graph is fixed.
One `execute_step` task is one fake call (or the effect), so every call result is its own checkpoint write and
`durability="sync"` makes it durable before the next superstep. Gates are not `interrupt()`: `schedule` records
`gate_waiting`, the graph ends when nothing else is runnable, and the worker re-invokes the thread after a decision.
Exactly-once charges/effects use the `once` table in the same transaction as the ledger/effect row.
APIs checked against the installed langgraph 1.2.19 / langgraph-checkpoint-postgres 3.2.0 sources: `ainvoke(..., durability=
"sync")` (pregel/main.py, "persisted synchronously before the next step starts"), `AsyncPostgresSaver.from_conn_string` +
`setup()` (checkpoint/postgres/aio.py; unqualified tables, hence the search_path option), `Send(node, arg)` (types.py).
Known cost: a superstep is a barrier, so a 900 s call blocks the dependents of every faster sibling.
"""
from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Annotated, Any, TypedDict

from harness import kill
from harness.digest import sha256_hex
from harness.fakes import FakeDriver, artifact_bytes, call_key
from harness.plan import Plan

SCHEMA = "langgraph"
CALL_USD = Decimal("0.010000")
DDL = f"""
CREATE SCHEMA IF NOT EXISTS {SCHEMA};
CREATE TABLE IF NOT EXISTS {SCHEMA}.runs (run_id text PRIMARY KEY, plan jsonb NOT NULL, revision int NOT NULL DEFAULT 1,
    status text NOT NULL DEFAULT 'running', wake int NOT NULL DEFAULT 0, driver_epoch int NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS {SCHEMA}.decisions (run_id text NOT NULL, step_id text NOT NULL, decision text NOT NULL,
    PRIMARY KEY (run_id, step_id));
CREATE TABLE IF NOT EXISTS {SCHEMA}.once (key text PRIMARY KEY, response jsonb);
CREATE TABLE IF NOT EXISTS {SCHEMA}.revisions (run_id text NOT NULL, revision int NOT NULL, steps text[] NOT NULL,
    PRIMARY KEY (run_id, revision));
ALTER TABLE {SCHEMA}.runs ADD COLUMN IF NOT EXISTS driver_epoch int NOT NULL DEFAULT 0;
ALTER TABLE {SCHEMA}.once ADD COLUMN IF NOT EXISTS response jsonb;
"""


class Fenced(RuntimeError):
    """This worker no longer owns the run (another worker claimed a newer driver_epoch): abort the drive, change nothing."""


def connect(url: str):
    import psycopg  # lazy: the adapter shape is importable without the bakeoff extra

    return psycopg.connect(url, autocommit=True)


def saver_url(url: str) -> str:
    """Checkpoint tables are unqualified, so the saver's connections get search_path = our own schema."""
    from psycopg.conninfo import make_conninfo

    return make_conninfo(url, options=f"-c search_path={SCHEMA}")


def _merge(a: dict | None, b: dict | None) -> dict:
    """Reducer: parallel tasks add deltas; `{"__replace__": v}` (schedule only) replaces the whole value."""
    if b and "__replace__" in b:
        return b["__replace__"]
    out = dict(a or {})
    for k, v in (b or {}).items():
        out[k] = _merge(out.get(k), v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class State(TypedDict, total=False):
    run_id: str
    revision: int
    plan: dict
    results: Annotated[dict, _merge]    # step -> {seq: response}; durable once the superstep that wrote it is checkpointed
    done: Annotated[dict, _merge]       # step -> sha256 (artifact bytes; gate: "<step>:<decision>")
    gates: Annotated[dict, _merge]      # step -> "waiting" | "approve" | "reject"
    committed: Annotated[dict, _merge]  # call_key -> True once schedule has seen the result in a checkpoint


def units(plan: Plan) -> int:
    return sum(len(s.calls) or 1 for s in plan.steps)


def charge_once_key(revision: int, key: str) -> str:
    return f"charge:{revision}:{key}"


def recursion_limit(plan: Plan) -> int:
    """Per plan: 2 supersteps per unit of work (execute + schedule), doubled for one replan restart, plus slack."""
    return 4 * units(plan) + 10


def affected(old: Plan, new: Plan) -> list[str]:
    """Steps whose spec changed in `new`, plus everything downstream of them."""
    prev = {s.id: s for s in old.steps}
    hit = {s.id for s in new.steps if prev.get(s.id) != s}
    grew = True
    while grew:
        grew = False
        for s in new.steps:
            if s.id not in hit and hit & set(s.needs):
                hit.add(s.id)
                grew = True
    return [s.id for s in new.steps if s.id in hit]


def route(state: State) -> list | str:
    """The fixed fan-out: one Send per runnable unit (next call of a step, or its effect); END when none."""
    from langgraph.graph import END
    from langgraph.types import Send

    plan, done, results = Plan.model_validate(state["plan"]), state.get("done", {}), state.get("results", {})
    sends = []
    for s in plan.steps:
        if s.id in done or s.gate or not set(s.needs) <= set(done):
            continue
        base = {"run_id": state["run_id"], "revision": state["revision"], "step": s.id,
                "inputs": {n: done[n] for n in s.needs}}
        if s.effect:
            sends.append(Send("execute_step", {**base, "effect_key": s.effect.effect_key.format(run_id=state["run_id"])}))
            continue
        have = results.get(s.id, {})
        seq = len(have) + 1
        prior = [have[str(i)] for i in range(1, seq)]
        sends.append(Send("execute_step", {**base, "seq": seq, "last": seq == len(s.calls), "prior": prior}))
    return sends or END


class Kernel:
    def __init__(self, url: str, recorder: Any, worker_id: str, time_scale: float):
        self.url, self.rec, self.wid = url, recorder, worker_id
        self.epochs: dict[str, int] = {}  # run_id -> driver_epoch this worker claimed (set by the worker before drive)
        self.driver = FakeDriver(Plan(plan_id="", gate_timeout_s=0, steps=[]), recorder, worker_id=worker_id,
                                 time_scale=time_scale)

    def build(self, checkpointer: Any) -> Any:
        from langgraph.graph import END, START, StateGraph

        g = StateGraph(State)
        g.add_node("schedule", self.schedule)
        g.add_node("execute_step", self.execute_step)
        g.add_edge(START, "schedule")
        g.add_conditional_edges("schedule", route, ["execute_step", END])
        g.add_edge("execute_step", "schedule")
        return g.compile(checkpointer=checkpointer)

    async def schedule(self, state: State) -> dict:
        run_id = state["run_id"]
        with connect(self.url) as c:
            plan_json, revision = c.execute(f"SELECT plan, revision FROM {SCHEMA}.runs WHERE run_id = %s", (run_id,)).fetchone()
            decisions = dict(c.execute(f"SELECT step_id, decision FROM {SCHEMA}.decisions WHERE run_id = %s",
                                       (run_id,)).fetchall())
        plan = Plan.model_validate(plan_json)
        self.driver.plan = plan
        results, done, gates, committed = (dict(state.get(k, {})) for k in ("results", "done", "gates", "committed"))
        if state.get("revision") not in (None, revision):  # a replan: restart every affected step under the new revision
            for sid in affected(Plan.model_validate(state["plan"]), plan):
                for d in (results, done, gates):
                    d.pop(sid, None)
                committed = {k: v for k, v in committed.items() if not k.startswith(f"{run_id}:{sid}:")}
            kill.point("replan.committed")
        for s in plan.steps:  # a full call set without `done` was fenced as stale (a later replan may have reverted it): redo
            if not s.effect and s.calls and len(results.get(s.id, {})) >= len(s.calls) and s.id not in done:
                results.pop(s.id)
                committed = {k: v for k, v in committed.items() if not k.startswith(f"{run_id}:{s.id}:")}
        for sid, rs in results.items():  # results that are in a checkpoint now: this is "call.committed"
            for seq in sorted(rs, key=int):
                key = call_key(run_id, sid, int(seq))
                if key not in committed:
                    kill.point("call.committed")
                    committed[key] = True
        for s in plan.steps:  # gates are data: waiting is recorded once, a stored decision resolves it
            if s.gate and s.id not in done and set(s.needs) <= set(done):
                if s.id not in gates:
                    self.rec.step_event(run_id, s.id, 1, "gate_waiting", self.wid)
                    kill.point("gate.waiting")
                    gates[s.id] = "waiting"
                if gates[s.id] == "waiting" and s.id in decisions:
                    self.rec.step_event(run_id, s.id, 1, "gate_resolved", self.wid)
                    gates[s.id] = decisions[s.id]
                    if decisions[s.id] == "approve":
                        done[s.id] = sha256_hex(f"{s.id}:approve")
        return {"revision": revision, "plan": plan_json, **{k: {"__replace__": v} for k, v in
                                                            (("results", results), ("done", done), ("gates", gates),
                                                             ("committed", committed))}}

    def _fence(self, c: Any, run_id: str) -> tuple[int, dict]:
        """Inside a transaction: the run row must still carry our driver_epoch (a claim by another worker bumps it)."""
        epoch, revision, plan = c.execute(f"SELECT driver_epoch, revision, plan FROM {SCHEMA}.runs WHERE run_id = %s FOR SHARE",
                                          (run_id,)).fetchone()
        if epoch != self.epochs[run_id]:
            raise Fenced(f"{run_id}: driver_epoch {epoch} != ours {self.epochs[run_id]}")
        return revision, plan

    async def execute_step(self, p: dict) -> dict:
        run_id, step, wid = p["run_id"], p["step"], self.wid
        if "effect_key" in p:  # at most once: the `once` row and the effect row share one transaction
            kill.point("effect.before")
            with connect(self.url) as c, c.transaction():
                self._fence(c, run_id)
                if self._once(c, f"effect:{p['effect_key']}"):
                    self.rec.effect(run_id, p["effect_key"], wid, conn=c)
            kill.point("effect.after")
            return {"done": {step: sha256_hex(p["effect_key"])}}
        seq, key = p["seq"], call_key(run_id, step, p["seq"])
        if seq == 1:
            self.rec.step_event(run_id, step, 1, "started", wid)
            kill.point("step.started")
        ckey = charge_once_key(p["revision"], key)  # per revision: re-issued calls after a replan are charged
        with connect(self.url) as c, c.transaction():
            self._fence(c, run_id)
            resp = self._stored(c, ckey)  # paid for already (worker died before its checkpoint): never call again
        if resp is None:
            kill.point("call.issued")  # FakeDriver records the issue itself, so this fires just before it
            resp = await self.driver.acall(run_id, step, seq, input_digests=p["inputs"])
            kill.point("call.returned")
            with connect(self.url) as c, c.transaction():
                self._fence(c, run_id)
                if self._once(c, ckey, resp):  # the response is stored with the charge
                    self.rec.charge(run_id, key, CALL_USD, wid, conn=c)
                else:
                    resp = self._stored(c, ckey)
        out: dict = {"results": {step: {str(seq): resp}}}
        if p["last"]:
            data = artifact_bytes(step, p["inputs"], [*p["prior"], resp])
            with connect(self.url) as c, c.transaction():  # fence: a replan holds the row lock while it bumps the revision
                self._fence(c, run_id)
                # stale only if a revision committed after this attempt's changed this step (the revisions table, not a plan diff)
                if c.execute(f"SELECT EXISTS (SELECT 1 FROM {SCHEMA}.revisions WHERE run_id = %s AND revision > %s "
                             "AND %s = ANY(steps))", (run_id, p["revision"], step)).fetchone()[0]:
                    return out  # stale: schedule will drop this step's results
                sha = self.rec.write_artifact(run_id, p["revision"], step, 1, f"{step}.json", data, wid, conn=c)
            self.rec.step_event(run_id, step, 1, "finished", wid)
            kill.point("step.finished")
            out["done"] = {step: sha}
        return out

    @staticmethod
    def _once(conn: Any, key: str, response: dict | None = None) -> bool:
        return conn.execute(f"INSERT INTO {SCHEMA}.once (key, response) VALUES (%s, %s::jsonb) ON CONFLICT DO NOTHING",
                            (key, None if response is None else json.dumps(response))).rowcount == 1

    @staticmethod
    def _stored(conn: Any, key: str) -> dict | None:
        row = conn.execute(f"SELECT response FROM {SCHEMA}.once WHERE key = %s", (key,)).fetchone()
        return None if row is None else row[0]

    async def drive(self, graph: Any, run_id: str) -> str:
        """Run the thread until the graph ends; returns the status the run is left in."""
        with connect(self.url) as c:
            plan = Plan.model_validate(c.execute(f"SELECT plan FROM {SCHEMA}.runs WHERE run_id = %s", (run_id,)).fetchone()[0])
        cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": recursion_limit(plan)}
        resume = (await graph.aget_state(cfg)).next  # unfinished superstep after a crash: continue it, do not re-start
        await graph.ainvoke(None if resume else {"run_id": run_id}, cfg, durability="sync")
        v = (await graph.aget_state(cfg)).values
        if set(v["done"]) >= {s.id for s in Plan.model_validate(v["plan"]).steps}:
            return "succeeded"
        return "waiting" if "waiting" in v["gates"].values() else "failed"


def env_worker() -> tuple[str, str, float]:
    return os.environ["BAKEOFF_DB_URL"], os.environ.get("BAKEOFF_WORKER_ID", "w1"), float(os.environ["BAKEOFF_TIME_SCALE"])
