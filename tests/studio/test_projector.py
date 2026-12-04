"""The studio's pure projector (docs/AGENT_STUDIO.md sections 4, 5, 6 and 12; docs/contracts/M7.md section 9.1; M7-8).

- Golden snapshots over the eight recorded logs of AGENT_STUDIO.md:494-502 (`contracts/golden/studio_scenario_<name>.v1.json`:
  the events, the plan revisions, the scope and a snapshot after each checkpoint), regenerated and compared as bytes;
  `DSA_WRITE_SCHEMAS=1` rewrites them. A golden file alone (its events and plans read back) projects to its snapshots.
- P1 to P7 (P1 without `cursor`, M7-D21; P8 is the service's), `apply_delta(snapshot n, deltas) == snapshot n + 1` after every
  event of every golden, a hypothesis property over random event sequences in each run's seq order, and the event to
  presence mapping row by row.
- Notes are withheld under `local_only` (M7-D21; section 4's "studio activity notes" row)."""
import ast
import functools
import json
import os
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from ds_agents.events import load_event_kinds
from ds_agents.events.listen import EventRow
from ds_agents.plan.ir import AgentId, PlanRevision
from ds_agents.studio import projector as p
from ds_agents.studio.models import PresenceState, StationId, StudioDelta, StudioScope, StudioSnapshot
from tests.studio import scenarios as sc
from tests.studio.scenarios import RUN_A, RUN_B, SCENARIOS, Scenario, T

GOLDEN = Path(__file__).resolve().parent.parent.parent / "contracts" / "golden"
SENTINEL = "ZQX-M7-SENTINEL"
RANK = {state: n for n, state in enumerate(get_args(PresenceState))}
EVERY = pytest.mark.parametrize("name", sorted(SCENARIOS))
ALL = StudioScope()


def ms(n: float) -> timedelta:
    return timedelta(milliseconds=n)


def run_fold(events, plans, scope=ALL, **kw):
    """The live fold: (state, the snapshot after each event, the deltas of each step)."""
    state, frames = p.EMPTY, []
    for event in events:
        before = p.snapshot(state, state.at, scope, **kw) if state.at else None
        state, deltas = p.fold(state, event, plans, scope=scope, **kw)
        frames.append((before, deltas, p.snapshot(state, state.at, scope, **kw)))
    return state, frames


def after(s: Scenario, kind: str, nth: int = 0, *, later: float = 0.0, scope: StudioScope | None = None) -> StudioSnapshot:
    """The snapshot just after the nth event of `kind` (plus `later` seconds)."""
    at = [i for i, e in enumerate(s.events) if e.kind == kind][nth]
    return p.project(s.events[:at + 1], s.plans, s.events[at].ts + timedelta(seconds=later), scope or s.scope)


def agent(snapshot: StudioSnapshot, name: str):
    return next(a for a in snapshot.agents if a.agent == name)


def station(snapshot: StudioSnapshot, name: str):
    return next(x for x in snapshot.stations if x.station == name)


def apply_all(snapshot: StudioSnapshot, deltas) -> StudioSnapshot:
    return functools.reduce(p.apply_delta, deltas, snapshot)


def check_step(before: StudioSnapshot | None, deltas, now: StudioSnapshot) -> None:
    """apply_delta(snapshot n, deltas) == snapshot n + 1; a step without deltas changed nothing but the instant."""
    if before is None:
        return
    if deltas:
        assert apply_all(before, deltas) == now
    else:
        live = tuple(t for t in before.transients if t.at + ms(t.duration_ms) > now.at)
        assert now == before.model_copy(update={"at": now.at, "transients": live})


def check_shape(snapshot: StudioSnapshot) -> None:
    """P4 and the fixed frame: seven agents in catalogue order, nine stations, state = the highest activity, else idle."""
    assert snapshot.cursor == ""
    assert tuple(a.agent for a in snapshot.agents) == get_args(AgentId)
    assert tuple(x.station for x in snapshot.stations) == get_args(StationId)
    for a in snapshot.agents:
        assert a.state == (min((act.state for act in a.activities), key=RANK.__getitem__) if a.activities else "idle")
        assert [(RANK[act.state], act.since) for act in a.activities] == sorted((RANK[x.state], x.since) for x in a.activities)
        assert "idle" not in {act.state for act in a.activities} and len(a.desk) <= 5
        assert all(act.note is None or len(act.note) <= 140 for act in a.activities)
    for t in snapshot.transients:
        assert t.at <= snapshot.at < t.at + ms(t.duration_ms)                                   # P5


# --- golden snapshots (AGENT_STUDIO.md:494-502) ------------------------------------------------------------------------------


def golden_document(s: Scenario) -> dict:
    checkpoints = []
    for n in s.checkpoints:
        at = max(e.ts for e in s.events[:n])
        checkpoints.append({"events": n, "at": at.isoformat(),
                            "snapshot": p.project(s.events[:n], s.plans, at, s.scope).model_dump(mode="json")})
    return {"name": s.name, "scope": s.scope.model_dump(mode="json"),
            "events": [e.model_dump(mode="json") for e in s.events],
            "plans": [plan.model_dump(mode="json") for revisions in s.plans.values() for plan in revisions.values()],
            "checkpoints": checkpoints}


def serialise(document: dict) -> bytes:
    return (json.dumps(document, indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def test_the_eight_recorded_logs_are_the_documents():
    assert set(SCENARIOS) == {"t0_question", "t1_step", "t2_ab_test", "retry_then_fail", "quota_pause_resume",
                              "noetrix_degraded", "l3_gate_outbox", "two_concurrent_runs"}


@EVERY
def test_golden_snapshots_are_the_generated_ones_and_the_file_alone_projects_to_them(name):
    path, generated = GOLDEN / f"studio_scenario_{name}.v1.json", serialise(golden_document(SCENARIOS[name]))
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(generated)
    assert path.read_bytes() == generated
    document = json.loads(path.read_bytes())
    events = [EventRow.model_validate(e) for e in document["events"]]
    plans = sc.index(*(PlanRevision.model_validate(x) for x in document["plans"]))
    scope = StudioScope.model_validate(document["scope"])
    assert document["checkpoints"]
    for checkpoint in document["checkpoints"]:
        at = datetime.fromisoformat(checkpoint["at"])
        snapshot = p.project(events[:checkpoint["events"]], plans, at, scope)
        assert snapshot == StudioSnapshot.model_validate(checkpoint["snapshot"])
        assert snapshot.model_dump(mode="json") == checkpoint["snapshot"]
        assert len(json.dumps(checkpoint["snapshot"], separators=(",", ":"))) <= 24_000          # AGENT_STUDIO.md:484


# --- P1 to P5 ----------------------------------------------------------------------------------------------------------------


def interleave(events, rng: random.Random) -> list[EventRow]:
    """A random commit order that keeps each run's seq order (what the service reads, M7-D21)."""
    queues = {}
    for event in sorted(events, key=lambda e: e.seq):
        queues.setdefault(event.run_id, []).append(event)
    out = []
    while queues:
        run = rng.choice(sorted(queues))
        out.append(queues[run].pop(0))
        if not queues[run]:
            del queues[run]
    return out


@EVERY
def test_p1_the_live_fold_in_any_chunking_equals_project_and_deltas_rebuild_each_snapshot(name):
    s, rng = SCENARIOS[name], random.Random(name)
    for scope in (s.scope, StudioScope(run_id=RUN_A), StudioScope(project="other-proj")):
        for _ in range(4):
            events = interleave(s.events, rng)
            state, frames = run_fold(events, s.plans, scope)
            for n, (before, deltas, now) in enumerate(frames, start=1):
                check_shape(now)
                check_step(before, deltas, now)
                assert all(d.cursor == "" and d.at == now.at for d in deltas)
                assert all(len(d.model_dump_json()) <= 2_000 for d in deltas)                    # AGENT_STUDIO.md:484
                assert now == p.project(events[:n], s.plans, now.at, scope)                       # any prefix, any chunking
            at = max(e.ts for e in s.events) + timedelta(seconds=rng.choice([0, 1, 5, 700]))
            assert p.snapshot(state, at, scope) == p.project(s.events, s.plans, at, scope)
            assert p.project(s.events, s.plans, at, scope).model_dump_json() == \
                p.project(events, s.plans, at, scope).model_dump_json()


@EVERY
def test_p2_folding_an_event_again_is_a_no_op(name):
    s, rng = SCENARIOS[name], random.Random(name)
    state, seen = p.EMPTY, []
    for event in s.events:
        state, _ = p.fold(state, event, s.plans)
        seen.append(event)
        for again in (event, rng.choice(seen)):
            same, deltas = p.fold(state, again, s.plans)
            assert same is state and deltas == ()


@EVERY
def test_p3_events_apply_in_run_seq_order_and_the_state_keeps_each_runs_last_seq(name):
    s, rng = SCENARIOS[name], random.Random(name)
    shuffled = list(s.events)
    rng.shuffle(shuffled)
    at = s.events[-1].ts
    assert p.project(shuffled, s.plans, at, s.scope) == p.project(s.events, s.plans, at, s.scope)
    state, _ = run_fold(s.events, s.plans)
    for run in {e.run_id for e in s.events}:
        assert state.last_seq(run) == max(e.seq for e in s.events if e.run_id == run)
    assert state.last_seq("run_01JZZZZZZZZZZZZZZZZZZZZZZZ") == 0
    backwards = [e.model_copy(update={"id": 10_000 - e.id}) for e in s.events]     # ids against seq (M7-D21): seq decides
    folded, _ = run_fold(backwards, s.plans)
    rng.shuffle(shuffled := list(backwards))
    assert p.project(shuffled, s.plans, at, s.scope) == p.snapshot(folded, at, s.scope)
    assert p.project(shuffled, s.plans, at, s.scope).runs != ()


def test_p4_several_activities_give_the_highest_state_and_the_sheet_lists_them_all():
    s = SCENARIOS["two_concurrent_runs"]
    both = agent(after(s, "step.started", 1), "analyst")                    # A works a tool, B thinks
    assert both.state == "working" and [(a.run_tag, a.state) for a in both.activities] == [("A", "working"), ("B", "thinking")]
    assert agent(after(s, "run.created", 0), "analyst").state == "idle"


def test_p5_a_transient_and_the_done_window_are_in_a_snapshot_exactly_inside_their_interval():
    s = SCENARIOS["t1_step"]
    at = s.events[0].ts
    for dt, there in ((-1, False), (0, True), (1199, True), (1200, False)):
        got = p.project(s.events[:1], s.plans, at + ms(dt), s.scope).transients
        assert [t.kind for t in got] == (["envelope"] if there else [])
    done = next(e.ts for e in s.events if e.kind == "step.completed")
    upto = [e for e in s.events if e.ts <= done]
    assert agent(p.project(upto, s.plans, done + ms(3999), s.scope), "analyst").state == "done"
    assert agent(p.project(upto, s.plans, done - ms(1), s.scope), "analyst").state == "idle"      # not before it starts
    assert agent(p.project(upto, s.plans, done + ms(4000), s.scope), "analyst").state == "idle"
    assert agent(p.project(upto, s.plans, done + ms(4000), s.scope), "analyst").since == done + ms(4000)


def test_tick_moves_the_instant_and_yields_the_deltas_of_what_expired():
    s = SCENARIOS["t1_step"]
    state, frames = run_fold(s.events, s.plans)
    before = frames[-1][2]
    assert agent(before, "analyst").state == "done"
    same, none = p.tick(state, state.at - ms(5))                             # never backwards
    assert same is state and none == ()
    later, deltas = p.tick(state, state.at + ms(4000))
    now = p.snapshot(later, later.at, StudioScope())
    assert {d.kind for d in deltas} == {"presence"} and agent(now, "analyst").state == "idle"
    assert apply_all(before, deltas) == now == p.project(s.events, s.plans, state.at + ms(4000), StudioScope())


def test_drop_run_removes_the_run_and_the_next_one_takes_its_tag():
    s = SCENARIOS["two_concurrent_runs"]
    state, frames = run_fold(s.events, s.plans)
    before = frames[-1][2]
    assert [(r.run_id, r.tag) for r in before.runs] == [(RUN_A, "A"), (RUN_B, "B")]
    dropped, deltas = p.drop_run(state, RUN_A)
    now = p.snapshot(dropped, dropped.at, StudioScope())
    assert [(r.run_id, r.tag) for r in now.runs] == [(RUN_B, "A")] and dropped.last_seq(RUN_A) == 0
    assert [d.run_id for d in deltas if d.kind == "run_removed"] == [RUN_A]
    assert apply_all(before, deltas) == now
    assert p.drop_run(dropped, RUN_A) == (dropped, ())


# --- apply_delta (M7.md section 9.1) -----------------------------------------------------------------------------------------


def test_apply_delta_replaces_by_kind_takes_the_cursor_and_the_instant_and_drops_what_expired():
    s = SCENARIOS["two_concurrent_runs"]
    _, frames = run_fold(s.events, s.plans)
    base = frames[-1][2]
    base = base.model_copy(update={"transients": (sc_transient("101:0", RUN_A, 0, 1000), sc_transient("102:0", RUN_B, 0, 9000))})
    at = base.transients[0].at + ms(1000)
    chip = base.runs[1].model_copy(update={"status": "paused"})
    out = p.apply_delta(base, StudioDelta(cursor="ab12cd34.7", at=at, kind="run", run=chip))
    assert out.cursor == "ab12cd34.7" and out.at == at and out.runs == (base.runs[0], chip)
    assert [t.id for t in out.transients] == ["102:0"]                       # t + duration <= at is gone
    assert out.agents == base.agents and out.stations == base.stations and out.banners == base.banners
    new = sc_transient("103:0", RUN_A, 500, 1000)
    out = p.apply_delta(base, StudioDelta(cursor="", at=at - ms(1), kind="transient", transient=new))
    assert [t.id for t in out.transients] == ["101:0", "102:0", "103:0"]
    out = p.apply_delta(base, StudioDelta(cursor="", at=at - ms(1), kind="run_removed", run_id=RUN_B))
    assert out.runs == base.runs[:1] and [t.id for t in out.transients] == ["101:0"]
    out = p.apply_delta(base, StudioDelta(cursor="", at=at, kind="banner", banners=("x",)))
    assert out.banners == ("x",)
    idle = station(base, "vault").model_copy(update={"state": "down", "label": "Noetrix"})
    out = p.apply_delta(base, StudioDelta(cursor="", at=at, kind="station", station=idle))
    assert station(out, "vault") == idle and tuple(x.station for x in out.stations) == get_args(StationId)
    critic = agent(base, "critic").model_copy(update={"state": "reviewing"})
    out = p.apply_delta(base, StudioDelta(cursor="", at=at, kind="presence", presence=critic))
    assert agent(out, "critic") == critic and tuple(a.agent for a in out.agents) == get_args(AgentId)
    first = base.runs[0].model_copy(update={"tag": "C"})                    # a replaced chip is sorted by its tag
    assert p.apply_delta(base, StudioDelta(cursor="", at=at, kind="run", run=first)).runs == (base.runs[1], first)


def sc_transient(id: str, run: str, start_ms: int, duration_ms: int):
    from ds_agents.studio.models import Transient
    return Transient(id=id, kind="envelope", run_id=run, source="door", target="intake", label="request",
                     at=T + ms(start_ms), duration_ms=duration_ms)


def test_diff_of_equal_snapshots_is_empty_and_diff_then_apply_is_the_identity_across_scenarios():
    a = p.project(SCENARIOS["t2_ab_test"].events[:14], SCENARIOS["t2_ab_test"].plans, T + ms(40_000), StudioScope())
    b = p.project(SCENARIOS["two_concurrent_runs"].events, SCENARIOS["two_concurrent_runs"].plans, T + ms(41_000), StudioScope())
    assert p.diff(a, a) == ()
    assert apply_all(a, p.diff(a, b)) == b


# --- the mapping, row by row (AGENT_STUDIO.md section 5) ---------------------------------------------------------------------


def test_run_created_and_classified_t0():
    s = SCENARIOS["t0_question"]
    first = after(s, "run.created")
    intake = agent(first, "intake")
    assert intake.state == "thinking" and intake.activities[0].title == "Reading the request"
    assert intake.activities[0].step_id is None and intake.activities[0].since == T
    assert [(t.kind, t.source, t.target, t.duration_ms, t.id) for t in first.transients] == \
        [("envelope", "door", "intake", 1200, "101:0")]
    assert [(r.tag, r.title, r.tier, r.status, r.usd, r.cap_usd) for r in first.runs] == \
        [("A", "What is a p-value?", "T0", "created", 0.0, None)]
    again = s.events[0].model_copy(update={"id": 999, "seq": 2, "ts": T + ms(1000), "data": s.events[0].data | {"title": "x"}})
    twice = p.project([s.events[0], again], s.plans, T + ms(1000), ALL)     # a second run.created changes nothing
    assert twice.runs[0].title == "What is a p-value?" and [t.id for t in twice.transients] == ["101:0"]
    answering = agent(after(s, "run.classified"), "intake")
    assert [(a.state, a.title) for a in answering.activities] == [("thinking", "Answering"), ("done", "Reading the request")]
    assert agent(after(s, "run.classified"), "planner").state == "idle"
    assert after(s, "llm.call").runs[0].usd == 0.01
    ended = after(s, "run.completed")
    assert [(a.state, a.title) for a in agent(ended, "intake").activities] == [("done", "Delivered")]
    assert ended.runs[0].status == "completed" and agent(after(s, "run.completed", later=4), "intake").state == "idle"


def test_classified_t2_hands_off_to_the_planner_who_drafts_until_the_plan_and_t1_hands_off_to_the_first_step():
    s = SCENARIOS["t2_ab_test"]
    snap = after(s, "run.classified")
    assert [(t.kind, t.source, t.target, t.duration_ms) for t in snap.transients if t.kind == "handoff"] == \
        [("handoff", "intake", "planner", 1600)]
    assert agent(snap, "intake").state == "handing_off" and agent(snap, "intake").activities[0].targets == ("planner",)
    assert agent(after(s, "run.classified", later=1.6), "intake").state == "done"
    assert [(a.state, a.title) for a in agent(snap, "planner").activities] == [("thinking", "Drafting the plan")]
    t1 = SCENARIOS["t1_step"]
    assert agent(after(t1, "run.classified"), "planner").state == "idle"
    planned = after(t1, "run.planned")
    assert [(t.source, t.target) for t in planned.transients if t.kind == "handoff"] == [("intake", "analyst")]
    assert planned.runs[0].cap_usd == 3.0


def test_the_plan_gate_sends_the_planner_to_the_owner_and_the_decision_stamps():
    s = SCENARIOS["t2_ab_test"]
    snap = after(s, "gate.opened")
    planner = agent(snap, "planner")
    assert planner.state == "waiting_owner"
    gate = planner.activities[0]
    assert (gate.reason, gate.gate_id, gate.step_id, gate.targets, gate.since) == \
        ("gate:plan", sc.GATE_1, None, ("owner",), T + ms(8000))
    assert (station(snap, "owner").state, station(snap, "owner").detail) == ("attention", {"gates": 1, "questions": 0})
    assert station(snap, "clock").detail["owner_wait"] is True
    # the plan is on the board: every step pending, the agents wait for their feeders
    assert agent(snap, "analyst").state == "waiting" and agent(snap, "analyst").activities[0].targets == ("data_engineer",)
    assert agent(snap, "reporter").activities[0].targets == ("analyst", "critic")
    assert agent(snap, "data_engineer").activities[0].targets == ()
    board = station(snap, "dag_board").detail["runs"][0]
    assert board["locked"] is False and [x["state"] for x in board["steps"]] == ["pending"] * 4
    decided = after(s, "gate.decided")
    assert agent(decided, "planner").state == "idle" and agent(decided, "planner").since == T + ms(30_000)
    assert [(t.kind, t.source, t.target, t.label, t.duration_ms) for t in decided.transients] == \
        [("gate_decided", "planner", "owner", "approve", 1500)]
    assert station(decided, "owner").state == "idle" and station(decided, "clock").detail["owner_wait"] is False
    assert station(after(s, "plan.locked"), "dag_board").detail["runs"][0]["locked"] is True


def test_step_ready_started_tool_call_and_result():
    s = SCENARIOS["t1_step"]
    queued = agent(after(s, "step.ready"), "analyst").activities[0]
    assert (queued.state, queued.title, queued.desk, queued.step_id, queued.run_tag) == \
        ("queued", "Describe the table", "analyst.stats", "stats.describe", "A")
    assert agent(after(s, "step.started"), "analyst").state == "thinking"
    assert agent(after(s, "llm.call"), "analyst").activities[0].model == "claude-sonnet-5-5"
    working = after(s, "tool.call")
    assert (agent(working, "analyst").state, agent(working, "analyst").activities[0].tool) == ("working", "sandbox.exec")
    assert station(working, "kernels").state == "busy"
    assert station(after(s, "sandbox.kernel_started"), "kernels").detail == {"kernels": ({"id": "k1", "state": "idle"},)}
    assert agent(after(s, "step.progress"), "analyst").activities[0].note == "running a cell"
    back = after(s, "tool.result")
    assert (agent(back, "analyst").state, agent(back, "analyst").activities[0].tool) == ("thinking", None)
    assert station(back, "kernels").state == "idle"
    assert [(c.alias, c.kind, c.run_tag) for c in agent(after(s, "artifact.registered"), "analyst").desk] == \
        [(sc.alias(RUN_A, "stats.describe", "result"), "result.json", "A")]
    done = after(s, "step.completed")
    assert [(a.state, a.title, a.step_id) for a in agent(done, "analyst").activities] == \
        [("done", "Describe the table", "stats.describe")]
    assert len(agent(done, "analyst").desk) == 1                            # the output and the registered artifact are one token
    assert station(done, "dag_board").detail["runs"][0]["steps"] == ({"id": "stats.describe", "state": "done"},)
    single = after(s, "step.started", scope=StudioScope(run_id=RUN_A))
    assert agent(single, "analyst").activities[0].run_tag == "Describe sales.csv"   # the title in single-run scope
    assert after(s, "step.started", scope=StudioScope(run_id=RUN_B)).runs == ()


def test_handoffs_reviewing_the_verdict_and_the_delivery():
    s = SCENARIOS["t2_ab_test"]
    ready = after(s, "step.ready", 1)                                       # stats.test, fed by data.load.table
    assert [(t.source, t.target, t.artifact_kinds, t.label) for t in ready.transients if t.kind == "handoff"] == \
        [("data_engineer", "analyst", ("table.parquet",), "table.parquet")]
    giver = agent(ready, "data_engineer")
    assert giver.state == "handing_off" and giver.activities[0].targets == ("analyst",)
    assert agent(after(s, "step.completed", 0), "analyst").activities[0].targets == ()     # its feeder is done: waits for nobody
    review = agent(after(s, "step.started", 2), "critic")
    assert (review.state, review.activities[0].targets) == ("reviewing", ("analyst",))
    verdict = [t for t in after(s, "critic.verdict").transients if t.kind == "verdict"]
    assert [(t.source, t.target, t.label, t.duration_ms) for t in verdict] == [("critic", "analyst", "pass", 3000)]
    delivery = [t for t in after(s, "artifact.published").transients if t.kind == "delivery"]
    assert [(t.source, t.target, t.artifact_kinds, t.duration_ms, t.label) for t in delivery] == \
        [("reporter", "owner", ("report.md",), 2400, sc.alias(RUN_A, "report.write", "report"))]
    eta = after(s, "eta.updated")
    assert (eta.runs[0].eta_p50_s, eta.runs[0].eta_p80_s) == (40.0, 70.0) and station(eta, "clock").detail["p50_s"] == 40.0
    end = after(s, "run.completed")
    took_part = {"intake", "planner", "data_engineer", "analyst", "critic", "reporter"}
    assert {a.agent for a in end.agents if a.state == "done"} == took_part and agent(end, "researcher").state == "idle"
    assert end.runs[0].usd == pytest.approx(0.2) and station(end, "ledger").label == "$0.20 / $3.00"


def test_a_step_that_retries_and_then_fails():
    s = SCENARIOS["retry_then_fail"]
    failed = agent(after(s, "step.failed"), "analyst")
    assert (failed.state, failed.activities[0].reason, failed.activities[0].attempt) == ("blocked", "timeout", 1)
    retry = agent(after(s, "step.retry"), "analyst")
    assert retry.state == "blocked" and [(f.kind, f.label, f.step_id) for f in retry.flags] == \
        [("retrying", "retry 2/2", "stats.describe")]
    again = agent(after(s, "step.started", 1), "analyst")
    assert (again.state, again.activities[0].attempt, again.flags) == ("thinking", 2, ())
    assert station(after(s, "step.failed", 1), "dag_board").detail["runs"][0]["steps"][0]["state"] == "failed"
    assert agent(after(s, "run.failed"), "intake").state == "idle"          # nobody is "done" when a run fails
    assert agent(after(s, "run.failed", later=5.9), "analyst").state == "blocked"       # blocked for 6 s after the run ends
    gone = after(s, "run.failed", later=6)
    assert agent(gone, "analyst").state == "idle" and gone.runs[0].status == "failed"
    assert {a.state for a in gone.agents} == {"idle"}                       # a failed run shows no "done"


def test_a_pause_shows_paused_on_every_activity_of_the_run_and_resume_derives_the_states_again():
    s = SCENARIOS["quota_pause_resume"]
    paused = agent(after(s, "run.paused_quota"), "analyst").activities[0]
    assert (paused.state, paused.reason, paused.since) == ("paused", "quota", T + ms(6000))
    assert after(s, "run.paused_quota").runs[0].status == "paused_quota"
    resumed = agent(after(s, "run.resumed"), "analyst").activities[0]
    assert (resumed.state, resumed.reason, resumed.since) == ("thinking", None, T + ms(5000))
    log = sc.Log()
    sc._t1(log, RUN_A, 0, title="x")
    log.add(RUN_A, 5, "run.paused", status="paused")
    by_owner = agent(p.project(log.rows, s.plans, T + ms(5000), StudioScope()), "analyst").activities[0]
    assert (by_owner.state, by_owner.reason) == ("paused", "by_owner")


def test_noetrix_degraded_mid_run():
    s = SCENARIOS["noetrix_degraded"]
    turned = agent(after(s, "knowledge.route_decided"), "researcher").activities[0]
    assert (turned.state, turned.targets) == ("thinking", ("vault",))
    assert station(after(s, "tool.call"), "vault").state == "busy"
    down = after(s, "service.degraded")
    assert (station(down, "vault").state, station(down, "vault").label) == ("degraded", "Noetrix · degraded")
    assert SENTINEL not in down.model_dump_json() and "did not answer" not in down.model_dump_json()
    degraded = after(s, "step.degraded")
    assert degraded.banners == ("no_vault_evidence",)
    assert [(f.kind, f.label) for f in agent(degraded, "researcher").flags] == [("degraded", "no_vault_evidence")]
    assert [(f.kind) for f in agent(after(s, "step.ready", 1), "researcher").flags] == ["degraded"]   # for the rest of the run
    assert station(after(s, "service.recovered"), "vault").state == "idle"
    assert after(s, "service.recovered").banners == ("no_vault_evidence",)


def test_an_l3_gate_through_the_outbox():
    s = SCENARIOS["l3_gate_outbox"]
    gate = agent(after(s, "gate.opened"), "reporter")
    assert (gate.state, gate.activities[0].reason, gate.activities[0].title, gate.activities[0].step_id) == \
        ("waiting_owner", "gate:approve_l3", "Push the report", "report.publish")
    assert [a.state for a in gate.activities] == ["waiting_owner", "queued"]
    assert station(after(s, "gate.opened"), "outbox").state == "idle"
    pushing = after(s, "tool.call")
    assert (station(pushing, "outbox").state, agent(pushing, "reporter").activities[0].tool) == ("attention", "git.push")
    assert station(after(s, "tool.result"), "outbox").state == "idle"


def test_two_runs_get_tags_in_the_order_of_run_created_and_a_scope_keeps_one():
    s = SCENARIOS["two_concurrent_runs"]
    end = after(s, "run.completed")
    assert [(r.run_id, r.tag, r.status, r.cap_usd) for r in end.runs] == \
        [(RUN_A, "A", "completed", 3.0), (RUN_B, "B", "running", 5.0)]
    assert station(end, "ledger").label == "$0.00 / $8.00"
    assert agent(after(s, "step.queued"), "analyst").activities[-1].reason == "per_class"
    warned = after(s, "check.warn")
    assert [(f.kind, f.label, f.run_id) for f in agent(warned, "analyst").flags] == [("check_warned", "stats.sample_size", RUN_B)]
    assert [(t.kind, t.target, t.label, t.duration_ms) for t in warned.transients] == \
        [("check_flag", "analyst", "stats.sample_size", 3000)]
    only_b = after(s, "run.completed", scope=StudioScope(project="other-proj"))
    assert [(r.run_id, r.tag) for r in only_b.runs] == [(RUN_B, "A")]
    assert {a.run_id for a in agent(only_b, "analyst").activities} == {RUN_B}
    assert p.tag(0) == "A" and p.tag(25) == "Z" and p.tag(26) == "AA" and p.tag(27) == "AB"


def test_more_rows_questions_skips_kernels_budget_and_the_desk_keeps_five():
    log, s = sc.Log(), "stats.describe"
    sc._t1(log, RUN_A, 0, title="x")
    log.add(RUN_A, 5, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 6, "question.asked", s, actor="agent:analyst", question_id="q1", batch_id="b1", owner_attempt=1,
            default_option=None, deadline_at=None)
    log.add(RUN_A, 7, "question.asked", question_id="q2", batch_id="b1", owner_attempt=None, default_option=None,
            deadline_at=None)
    plans = SCENARIOS["t1_step"].plans

    def now(seconds: float = 0.0) -> StudioSnapshot:
        return p.project(log.rows, plans, log.rows[-1].ts + timedelta(seconds=seconds), StudioScope())

    assert [(a.state, a.reason) for a in agent(now(), "analyst").activities] == \
        [("waiting_owner", "question"), ("thinking", None)]
    assert agent(now(), "intake").state == "waiting_owner"                  # a question nobody owns is the front desk's
    assert station(now(), "owner").detail == {"gates": 0, "questions": 2}
    log.add(RUN_A, 8, "question.answered", s, question_id="q1", batch_id="b1", option="a", answered_by="owner:1")
    log.add(RUN_A, 8, "question.defaulted", question_id="q2", batch_id="b1")
    assert agent(now(), "analyst").state == "thinking" and station(now(), "owner").state == "idle"
    for n in range(7):
        log.add(RUN_A, 9 + n, "artifact.registered", s, alias=sc.alias(RUN_A, s, f"out{n}"), sha256=sc.SHA, kind="figure.png",
                size=1, revision=1, attempt=1, previous_sha256=None)
    assert [c.alias.rpartition("/")[2] for c in agent(now(), "analyst").desk] == ["out2", "out3", "out4", "out5", "out6"]
    log.add(RUN_A, 19, "artifact.registered", s, alias=sc.alias(RUN_A, s, "out3"), sha256=sc.SHA, kind="figure.png", size=2,
            revision=1, attempt=2, previous_sha256=sc.SHA)
    assert [c.alias.rpartition("/")[2] for c in agent(now(), "analyst").desk] == ["out2", "out4", "out5", "out6", "out3"]
    log.add(RUN_A, 20, "sandbox.kernel_started", kernel_id="k1", profile="small", mem=1)
    log.add(RUN_A, 21, "sandbox.oom", kernel_id="k1", profile="small", mem=1, mem_peak=2, oom_cause="limit", next_profile=None)
    assert (station(now(), "kernels").state, station(now(), "kernels").detail["kernels"]) == \
        ("attention", ({"id": "k1", "state": "oom"},))
    log.add(RUN_A, 22, "sandbox.egress", kernel_id="k1", host="pypi.org")
    assert station(now(), "kernels").detail["kernels"] == ({"egress_host": "pypi.org", "id": "k1", "state": "oom"},)
    log.add(RUN_A, 23, "sandbox.reaped", kernel_id="k1")
    assert station(now(), "kernels").detail == {"kernels": ()}
    log.add(RUN_A, 24, "budget.warning_80", kind="llm_usd", scope="run", used="2.5", cap="3")
    assert (station(now(), "ledger").state, station(now(), "ledger").detail["budget"]) == ("attention", "warning_80")
    log.add(RUN_A, 25, "budget.exhausted", revision=1, attempt=1, kind="llm_usd", used=3.0, cap=3.0)
    assert (station(now(), "ledger").state, station(now(), "ledger").detail["budget"]) == ("down", "exhausted")
    log.add(RUN_A, 25.5, "budget.warning_80", kind="tokens", scope="run", used="2.5", cap="3")
    assert station(now(), "ledger").state == "down"                         # exhausted stays exhausted
    log.add(RUN_A, 26, "security.injection_suspect", s, revision=1, attempt=1, call_seq=1, tool="web.fetch", sha256=sc.SHA,
            pattern="ignore_previous")
    log.add(RUN_A, 26, "check.fail", s, revision=1, attempt=1, check_id="stats.power", detail="x")
    assert [(f.kind, f.label) for f in agent(now(), "analyst").flags] == \
        [("check_failed", "stats.power"), ("injection_suspect", "suspicious text ignored")]
    log.add(RUN_A, 27, "knowledge.argus_progress", stage="judging")
    log.add(RUN_A, 27, "tool.call", s, revision=1, attempt=1, call_seq=2, tool="argus.research", level="L2", args_sha256=sc.SHA)
    assert (station(now(), "window").state, station(now(), "window").label) == ("busy", "ARGUS · judging")
    log.add(RUN_A, 28, "service.degraded", service="anthropic", reason="x")
    log.add(RUN_A, 28, "llm.call", s, served_model="m", provider="anthropic", usd=0.0)
    assert [f.label for f in agent(now(), "analyst").flags if f.kind == "provider_degraded"] == ["anthropic"]
    log.add(RUN_A, 29, "knowledge.conflict", s)
    assert [(t.kind, t.target, t.label) for t in now().transients if t.at == T + ms(29_000)] == \
        [("check_flag", "analyst", "conflict between sources")]
    log.add(RUN_A, 30, "step.skipped", s, revision=1, attempt=1, reason="when")
    quiet = now()
    assert agent(quiet, "analyst").state == "idle" and agent(quiet, "analyst").flags != ()   # ends silently: no "done"
    assert station(quiet, "dag_board").detail["runs"][0]["steps"][0]["state"] == "skipped"
    log.add(RUN_A, 31, "run.cancelled", status="cancelled")
    assert agent(now(), "analyst").flags == () and now().runs[0].status == "cancelled"


def test_edges_of_the_rows_gate_owners_expiry_retries_and_what_a_new_attempt_clears():
    log = sc.Log()
    log.start(RUN_A, 0, "T3", title="x")
    log.add(RUN_A, 5, "run.planned", revision=1, digest=sc.SHA, reason="initial")
    plans = sc.index(sc.plan(RUN_A, sc.AB_STEPS, tier="T3"))

    def now(seconds: float = 0.0) -> StudioSnapshot:
        return p.project(log.rows, plans, log.rows[-1].ts + timedelta(seconds=seconds), ALL)

    def handoffs() -> list[tuple[str | None, str | None]]:
        return [(t.source, t.target) for t in now().transients if t.kind == "handoff"]

    assert handoffs() == [] and agent(now(), "planner").state == "done"     # T3 drafted a plan; no T1 handoff at run.planned
    for n, (kind, step_id, owner) in enumerate((("review", None, "reporter"), ("report", None, "reporter"),
                                                ("phase", None, "planner"), ("deviation", None, "planner"),
                                                ("phase", "stats.test", "analyst"), ("review", "data.load", "data_engineer"))):
        gate = f"gate_01J{n}AAAAAAAAAAAAAAAAAAAAAA"
        log.add(RUN_A, 6, "gate.opened", step_id, gate_id=gate, gate_kind=kind)
        mine = [a for a in agent(now(), owner).activities if a.gate_id == gate]
        assert [(a.state, a.reason) for a in mine] == [("waiting_owner", f"gate:{kind}")], (kind, step_id)
        log.add(RUN_A, 6, "gate.cancelled", step_id, gate_id=gate, gate_kind=kind, reason="x")
        assert station(now(), "owner").detail["gates"] == 0 and now().transients == ()     # cancelled: no stamp
    log.add(RUN_A, 10, "gate.opened", gate_id=sc.GATE_1, gate_kind="plan")
    log.add(RUN_A, 20, "gate.expired", actor="system", gate_id=sc.GATE_1, gate_kind="plan", action="reject")
    log.add(RUN_A, 20, "gate.decided", actor="system", gate_id=sc.GATE_1, gate_kind="plan", action="reject", decided_by="timeout")
    assert [(t.kind, t.label, t.source, t.target) for t in now().transients] == [("gate_decided", "expired", "planner", "owner")]
    for step_id in ("data.load", "stats.test"):
        log.add(RUN_A, 30, "step.ready", step_id, revision=1, attempt=1)
        log.add(RUN_A, 30, "step.started", step_id, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 31, "step.degraded", "stats.test", revision=1, attempt=1, degradation="small_sample")
    log.add(RUN_A, 31, "check.warn", "stats.test", revision=1, attempt=1, check_id="stats.power")
    log.add(RUN_A, 31, "tool.call", "stats.test", call_seq=1, tool="sandbox.exec", level="L1")
    log.add(RUN_A, 31, "sandbox.timeout", kernel_id="k1", profile="small", timeout_s_used=60)
    assert (station(now(), "kernels").state, station(now(), "kernels").detail["kernels"][0]["state"]) == ("attention", "timeout")
    log.add(RUN_A, 32, "step.failed", "stats.test", revision=1, attempt=1, error={"failure": "oom", "message": "x"})
    assert agent(now(), "analyst").activities[0].tool is None and station(now(), "kernels").state == "attention"
    log.add(RUN_A, 40, "step.retry", "stats.test", revision=1, attempt=2, previous_attempt=1, failure="oom")
    log.add(RUN_A, 40, "step.ready", "stats.test", revision=1, attempt=2)
    assert handoffs() == [] and agent(now(), "analyst").state == "queued"     # a retry sends no second parcel
    assert {f.kind for f in agent(now(), "analyst").flags} == {"degraded", "check_warned", "retrying"}
    log.add(RUN_A, 41, "step.started", "stats.test", revision=1, attempt=2, resource="batch")
    assert [(f.kind, f.label) for f in agent(now(), "analyst").flags] == [("degraded", "small_sample")]   # the rest of the run
    log.add(RUN_A, 42, "plan.revision_applied", revision=1, digest=sc.SHA)
    assert handoffs() == []                                                 # only the first plan of a T1 run hands off
    log.add(RUN_A, 43, "step.failed", "stats.test", revision=1, attempt=2, error={"message": "x"})
    assert agent(now(), "analyst").activities[0].reason == "failed"         # no error class: the fixed word
    log.add(RUN_A, 44, "run.paused", status="paused")
    states = {a.agent: a.state for a in now().agents}                       # blocked outranks paused; the rest is paused
    assert (states["analyst"], states["data_engineer"], states["critic"]) == ("blocked", "paused", "paused")
    log.add(RUN_A, 45, "run.completed", status="completed")
    assert agent(now(), "analyst").state == "done" and agent(now(4), "analyst").state == "idle"   # completed: no blocked tail


def test_a_t1_runs_later_revision_sends_no_second_handoff_from_intake():
    log = sc.Log()
    sc._t1(log, RUN_A, 0, title="x")
    log.add(RUN_A, 50, "plan.revision_applied", revision=1, digest=sc.SHA)
    assert p.project(log.rows, SCENARIOS["t1_step"].plans, T + ms(50_000), ALL).transients == ()


def test_a_new_revision_redraws_the_board_and_keeps_what_runs():
    log = sc.Log()
    sc._t1(log, RUN_A, 0, title="x")
    log.add(RUN_A, 5, "step.started", "stats.describe", revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 6, "plan.revision_proposed", revision=2, digest=sc.SHA, parent_revision=1)
    log.add(RUN_A, 7, "plan.revision_applied", revision=2, digest=sc.SHA, parent_revision=1)
    more = (sc.step("report.write", "reporter", inputs=("stats.describe.result",)),
            sc.step("stats.more", "analyst", depends_on=("stats.describe",)))
    two = sc.plan(RUN_A, sc.ONE_STEP + more, tier="T1", revision=2, policy="local_only")
    plans = sc.index(sc.plan(RUN_A, sc.ONE_STEP, tier="T1"), two)
    assert agent(p.project(log.rows[:-1], plans, T + ms(6000), StudioScope()), "reporter").state == "idle"   # proposed: not yet
    snap = p.project(log.rows, plans, T + ms(7000), StudioScope())
    assert agent(snap, "analyst").state == "thinking" and agent(snap, "reporter").activities[0].targets == ("analyst",)
    assert [x["state"] for x in station(snap, "dag_board").detail["runs"][0]["steps"]] == ["running", "pending", "pending"]
    assert [(a.state, a.targets) for a in agent(snap, "analyst").activities] == [("thinking", ()), ("waiting", ())] # itself


# --- P6 and the withheld notes -----------------------------------------------------------------------------------------------


def test_p6_only_allow_listed_text_leaves_the_events_and_a_note_is_cut_to_140():
    s = SCENARIOS["t2_ab_test"]
    log = sc.Log()
    log.rows = [e.model_copy(update={"summary": SENTINEL, "data": e.data | {"junk": SENTINEL}}) for e in s.events[:14]]
    log._seqs[RUN_A], log._ids = 14, iter(range(900, 999))
    step = "stats.test"
    log.add(RUN_A, 43.0, "step.progress", step, revision=1, attempt=1, note="n" * 150)
    log.add(RUN_A, 43.05, "tool.call", step, call_seq=1, tool="sandbox.exec", level="L1", args_sha256=SENTINEL, args=SENTINEL)
    log.add(RUN_A, 43.05, "tool.call", step, call_seq=2, tool=SENTINEL + " x", level="L1")
    log.add(RUN_A, 43.1, "step.failed", step, revision=1, attempt=1, error={"failure": "oom", "message": SENTINEL})
    log.add(RUN_A, 43.2, "service.degraded", service="noetrix", reason=SENTINEL, detail=SENTINEL)
    log.add(RUN_A, 43.2, "service.degraded", service=SENTINEL, reason=SENTINEL)
    log.add(RUN_A, 43.3, "check.fail", step, revision=1, attempt=1, check_id="stats.power", detail=SENTINEL)
    log.add(RUN_A, 43.3, "check.warn", step, revision=1, attempt=1, check_id=SENTINEL, detail=SENTINEL)
    log.add(RUN_A, 43.4, "gate.opened", step, gate_id=sc.GATE_2, gate_kind=SENTINEL, payload_sha256=SENTINEL)
    log.add(RUN_A, 43.5, "gate.decided", step, gate_id=sc.GATE_2, action=SENTINEL, feedback=SENTINEL, option=SENTINEL)
    log.add(RUN_A, 43.6, "question.asked", step, question_id=SENTINEL, default_option=SENTINEL)
    log.add(RUN_A, 43.8, "critic.verdict", "critic.results", status="revise", flags=[SENTINEL], cut_numbers=[SENTINEL, "7"],
            rubric=SENTINEL)
    log.add(RUN_A, 43.9, "step.degraded", step, degradation=SENTINEL + "!")
    log.add(RUN_A, 44.0, "knowledge.argus_progress", stage=SENTINEL + " x")
    log.add(RUN_A, 44.0, "sandbox.egress", kernel_id="k1", host=SENTINEL + "/x?y")
    log.add(RUN_A, 44.0, "artifact.registered", step, alias=SENTINEL, kind="result.json")
    log.add(RUN_A, 44.0, "artifact.published", alias=SENTINEL, published_path=SENTINEL)
    log.add(RUN_A, 44.0, "plan.deviation", field=SENTINEL, locked=SENTINEL, proposed=SENTINEL, reason=SENTINEL)
    log.add(RUN_A, 44.0, "run.paused", status=SENTINEL, reason=SENTINEL)
    log.add(RUN_A, 44.1, "run.resumed", status=SENTINEL, reason=SENTINEL)
    log.add(RUN_A, 44.2, "step.retry", step, attempt=2, failure=SENTINEL + " x")
    log.add(RUN_A, 44.3, "run.failed", status="failed", reason=SENTINEL)
    plans = sc.index(sc.plan(RUN_A, sc.AB_STEPS, goal=SENTINEL))
    state, frames = run_fold(log.rows, plans)
    for _, deltas, now in frames:
        assert SENTINEL not in now.model_dump_json()
        assert all(SENTINEL not in d.model_dump_json() for d in deltas)
    assert SENTINEL not in repr(state.counters())
    at_note = p.project(log.rows[:15], plans, log.rows[14].ts, StudioScope())
    note = agent(at_note, "analyst").activities[0].note
    assert len(note) == 140 and note.startswith("n" * 139)
    texts = "".join(now.model_dump_json() for _, _, now in frames)          # what did pass: the closed words and ids
    for allowed in ("stats.power", "sandbox.exec", "revise · 1 flag · 2 numbers cut", '"reason":"oom"', "Two-sample test",
                    '"label":"check"', '"reason":"gate"', '"label":"decided"', '"reason":"by_owner"', "retry 2/2"):
        assert allowed in texts, allowed


def _with_note(policy: str | None, **kw) -> tuple[StudioSnapshot, list[StudioDelta]]:
    s = SCENARIOS["t1_step"]
    plans = sc.index(sc.plan(RUN_A, sc.ONE_STEP, tier="T1", policy=policy)) if policy else {}
    events = [e for e in s.events if e.kind != "step.completed"][:11]
    _, frames = run_fold(events, plans, **kw)
    return p.project(events, plans, events[-1].ts, StudioScope(), **kw), [d for _, ds, _ in frames for d in ds]


def test_notes_are_withheld_under_local_only_and_whenever_the_policy_is_not_known():
    for policy in ("cloud_ok", "redacted"):
        snapshot, deltas = _with_note(policy)
        assert agent(snapshot, "analyst").activities[0].note == "running a cell"
        assert any("running a cell" in d.model_dump_json() for d in deltas)
    for policy, kw in (("local_only", {}), ("cloud_ok", {"withhold_notes": frozenset({RUN_A})})):
        snapshot, deltas = _with_note(policy, **kw)
        assert agent(snapshot, "analyst").state == "thinking" and agent(snapshot, "analyst").activities[0].note is None
        assert "running a cell" not in snapshot.model_dump_json()
        assert all("running a cell" not in d.model_dump_json() for d in deltas)
    snapshot, _ = _with_note(None)                                          # no plan in the index: nothing to show, and counted
    assert "running a cell" not in snapshot.model_dump_json() and agent(snapshot, "analyst").state == "idle"


def test_a_step_event_without_its_plan_and_an_event_before_run_created_are_counted_not_guessed():
    s = SCENARIOS["t1_step"]
    state, _ = run_fold(s.events, {})
    assert state.counters()["studio_unplanned_events"] > 0 and state.counters()["studio_unknown_kinds"] == 0
    state, deltas = p.fold(p.EMPTY, s.events[4], s.plans)                  # the run's run.created was never folded
    assert deltas == () and state.counters()["studio_orphan_events"] == 1
    assert p.snapshot(state, s.events[4].ts, StudioScope()).runs == ()


# --- P7: totality ------------------------------------------------------------------------------------------------------------


def test_p7_every_registered_kind_has_a_mapping_or_is_an_explicit_no_op():
    kinds = set(load_event_kinds())
    assert not set(p.HANDLERS) & p.NO_EFFECT
    assert set(p.HANDLERS) | p.NO_EFFECT == kinds, sorted(kinds ^ (set(p.HANDLERS) | p.NO_EFFECT))
    # the no-ops are AGENT_STUDIO.md:187's and the kinds later milestones added without a presence
    assert p.NO_EFFECT == {
        "run.draining", "budget.reserved", "run.forked", "run.fenced", "run.claimed", "call.reissued_uncommitted",
        "step.slot_acquired", "step.continued", "step.quota_wait", "tool.refused", "check.pass", "plan.deviation",
        "sandbox.measurement_invalid", "sandbox.cpu_unattributed", "hook.fired", "hook.paused", "data.rows_viewed"}


@pytest.mark.parametrize("kind", sorted(load_event_kinds()))
def test_p7_each_kind_folds_into_a_valid_snapshot_and_a_no_op_changes_nothing(kind):
    s = SCENARIOS["t2_ab_test"]
    state, _ = run_fold(s.events[:14], s.plans)
    before = p.snapshot(state, state.at, StudioScope())
    row = s.events[13].model_copy(update={"id": 999, "seq": 15, "kind": kind, "data": {}})
    after_, deltas = p.fold(state, row, s.plans)
    now = p.snapshot(after_, after_.at, StudioScope())
    check_shape(now)
    check_step(before, deltas, now)
    assert after_.last_seq(RUN_A) == 15 and after_.counters()["studio_unknown_kinds"] == 0
    if kind in p.NO_EFFECT:
        assert deltas == () and now == before


def test_an_unknown_kind_is_ignored_and_counted():
    s = SCENARIOS["t1_step"]
    state, _ = run_fold(s.events[:6], s.plans)
    row = s.events[5].model_copy(update={"id": 999, "seq": 7, "kind": "studio.not_a_kind"})
    after_, deltas = p.fold(state, row, s.plans)
    assert deltas == () and after_.counters()["studio_unknown_kinds"] == 1 and after_.last_seq(RUN_A) == 7
    assert p.snapshot(after_, state.at, StudioScope()) == p.snapshot(state, state.at, StudioScope())


# --- purity ------------------------------------------------------------------------------------------------------------------


def test_the_projector_is_pure_no_clock_no_randomness_no_io():
    source = Path(p.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {n.module if isinstance(n, ast.ImportFrom) else a.name
                for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom) for a in n.names}
    assert imported <= {"__future__", "unicodedata", "re", "math", "collections.abc", "dataclasses", "datetime", "typing",
                        "ds_agents.payloads", "ds_agents.plan.ir", "ds_agents.studio.models", "ds_agents.events.listen"}
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic", "open", "read_text", "write_text", "random", "getenv"}
    s = SCENARIOS["t2_ab_test"]
    one = p.project(s.events, s.plans, s.events[-1].ts, s.scope).model_dump_json()
    assert one == p.project(list(reversed(s.events)), s.plans, s.events[-1].ts, s.scope).model_dump_json()
    state, _ = run_fold(s.events[:10], s.plans)
    frozen = p.snapshot(state, state.at, StudioScope())
    p.fold(state, s.events[10], s.plans)                                    # folding never changes the state it was given
    assert p.snapshot(state, state.at, StudioScope()) == frozen


# --- a property over random event sequences in each run's seq order ----------------------------------------------------------

KINDS = sorted(load_event_kinds()) + ["studio.not_a_kind"]
STEPS = [x.id for x in sc.AB_STEPS] + [None, "nobody.knows"]
JUNK = st.sampled_from([None, 0, -1, 2.5, True, "", "x y", SENTINEL, ["a"], {"a": 1}, float("inf"), "T9", "9" * 300])
GOOD = {
    "revision": st.sampled_from([1, 2, 3]), "attempt": st.integers(1, 3), "call_seq": st.integers(1, 3),
    "tool": st.sampled_from(["sandbox.exec", "noetrix.search", "argus.research", "web.fetch", "git.push", "artifact.read"]),
    "level": st.sampled_from(["L0", "L1", "L3", "L4"]), "gate_id": st.sampled_from([sc.GATE_1, sc.GATE_2]),
    "gate_kind": st.sampled_from(["plan", "phase", "review", "approve_l3", "report"]),
    "question_id": st.sampled_from(["q1", "q2"]), "note": st.text(max_size=200),
    "tier": st.sampled_from(["T0", "T1", "T2", "T3"]),
    "service": st.sampled_from(["noetrix", "argus", "sandboxd", "anthropic"]), "kernel_id": st.sampled_from(["k1", "k2"]),
    "alias": st.sampled_from([sc.alias(RUN_A, "stats.test", "result"), sc.alias(RUN_B, "data.load", "table")]),
    "kind": st.sampled_from(["result.json", "table.parquet", "llm_usd"]),
    "error": st.fixed_dictionaries({"failure": st.sampled_from(["timeout", "oom", "transient"]), "message": st.just(SENTINEL)}),
    "usd": st.floats(0, 5), "used": st.sampled_from(["2.5", 2.5]), "cap": st.sampled_from(["3", 3.0]),
    "p50_s": st.floats(0, 900), "p80_s": st.floats(0, 900), "status": st.sampled_from(["running", "pass", "revise", "paused"]),
    "degradation": st.sampled_from(["no_vault_evidence", "unreviewed_output_banner"]), "check_id": st.just("stats.power"),
    "served_model": st.just("claude-sonnet-5-5"), "provider": st.sampled_from(["anthropic", "noetrix"]),
    "outputs": st.just([{"name": "result", "alias": sc.alias(RUN_A, "stats.test", "result"), "sha256": sc.SHA}]),
    "title": st.text(max_size=30), "project_id": st.sampled_from(["demo-proj", "other-proj"]),
    "action": st.sampled_from(["approve", "reject"]), "stage": st.just("judging"), "route": st.sampled_from(["noetrix", "argus"]),
    "host": st.just("pypi.org"), "cut_numbers": st.just(["1", "2"]), "flags": st.just(["f1"]), "failure": st.just("timeout")}
DATA = st.fixed_dictionaries({}, optional={k: st.one_of(v, v, v, JUNK) for k, v in GOOD.items()})
ROW = st.tuples(st.sampled_from(KINDS), st.sampled_from(STEPS), DATA, st.integers(0, 5000),
                st.sampled_from(["orchestrator", "owner:1", "agent:analyst", "agent:nobody"]))
PLANS = sc.index(sc.plan(RUN_A, sc.AB_STEPS), sc.plan(RUN_A, sc.AB_STEPS[:2], revision=2, policy="local_only"),
                 sc.plan(RUN_B, sc.KNOWLEDGE_STEPS + sc.PUSH_STEPS, project="other-proj", policy="redacted"))


@st.composite
def logs(draw) -> tuple[list[EventRow], random.Random]:
    rows, ids = [], iter(range(1, 10_000))
    for run in draw(st.sampled_from([(RUN_A,), (RUN_A, RUN_B), (RUN_B, RUN_A)])):
        t = draw(st.integers(0, 3000))
        body = draw(st.lists(ROW, max_size=25))
        project = "demo-proj" if run == RUN_A else "other-proj"
        tier = draw(st.sampled_from(["T0", "T1", "T2"]))
        first = ("run.created", None, {"tier": tier, "title": "t", "project_id": project}, 0, "o")
        for seq, (kind, step, data, dt, actor) in enumerate([first, *body], 1):
            t += dt
            rows.append(EventRow(id=next(ids), run_id=run, seq=seq, ts=T + ms(t), kind=kind, step_id=step, attempt=None,
                                 call_seq=None, actor=actor, level="info", summary=SENTINEL, data=data, cost=None,
                                 trace_id=None, span_id=None, schema_v=1))
    return rows, random.Random(draw(st.integers(0, 2**32)))


def without_notes(snapshot: StudioSnapshot) -> StudioSnapshot:
    agents = tuple(a.model_copy(update={"activities": tuple(x.model_copy(update={"note": None}) for x in a.activities)})
                   for a in snapshot.agents)
    return snapshot.model_copy(update={"agents": agents})


NOTE_ROWS = [EventRow(id=n, run_id=RUN_A, seq=n, ts=T, kind=kind, step_id=step, attempt=None, call_seq=None, actor="orchestrator",
                      level="info", summary=SENTINEL, data=data, cost=None, trace_id=None, span_id=None, schema_v=1)
             for n, (kind, step, data) in enumerate((("run.created", None, {"tier": "T2", "title": "t",
                                                                             "project_id": "demo-proj"}),
                                                     ("run.planned", None, {"revision": 1}),
                                                     ("step.progress", STEPS[0], {"note": SENTINEL})), 1)]


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(logs(), st.sampled_from([StudioScope(), StudioScope(run_id=RUN_A), StudioScope(project="other-proj")]),
       st.sampled_from([frozenset(), frozenset({RUN_B})]))
@example(log=(NOTE_ROWS, random.Random(0)), scope=StudioScope(), withheld=frozenset())    # rev_B/r4.py: a cloud_ok note
def test_random_event_sequences_in_each_runs_seq_order_keep_every_invariant(log, scope, withheld):
    rows, rng = log
    events = interleave(rows, rng)
    kw = {"withhold_notes": withheld}
    state, frames = run_fold(events, PLANS, scope, **kw)
    for before, deltas, now in frames:
        check_shape(now)                                                    # P4, P5
        check_step(before, deltas, now)                                     # apply_delta(snapshot n, deltas) == snapshot n + 1
        assert SENTINEL not in without_notes(now).model_dump_json()        # P6 (where a note may show: the two-policy walk)
    at = state.at + ms(rng.choice([0, 1, 1500, 4000, 6000, 600_000]))
    assert p.snapshot(state, at, scope, **kw) == p.project(rows, PLANS, at, scope, **kw)        # P1, P3
    again, deltas = p.fold(state, rng.choice(events), PLANS, scope=scope, **kw)                 # P2
    assert again is state and deltas == ()
    for _, _, now in frames:                                                # a withheld run shows no note
        assert all(a.note is None for x in now.agents for a in x.activities if a.run_id in withheld)
    later, deltas = p.tick(state, at, scope=scope, **kw)
    check_step(frames[-1][2], deltas, p.snapshot(later, later.at, scope, **kw))


# --- review findings: one event never stops the room, bounded state, the notes fail closed -----------------------------------


def running(policy: str = "cloud_ok") -> tuple[sc.Log, sc.PlanIndex]:
    """A T1 run whose one step runs."""
    log = sc.Log()
    sc._t1(log, RUN_A, 0, title="x")
    log.add(RUN_A, 5, "step.started", "stats.describe", revision=1, attempt=1, resource="batch")
    return log, sc.index(sc.plan(RUN_A, sc.ONE_STEP, tier="T1", policy=policy))


def live(log: sc.Log, plans, scope: StudioScope = ALL) -> StudioSnapshot:
    return p.project(log.rows, plans, max(e.ts for e in log.rows), scope)


@pytest.mark.parametrize("value", [10**400, -(10**400), float("nan"), float("inf"), "9" * 308, 2e12, True, -1])
def test_a_number_outside_its_range_is_not_read_and_never_an_error(value):
    log, plans = running()
    for n in range(3):
        log.add(RUN_A, 6 + n, "llm.call", "stats.describe", usd=value)
        log.add(RUN_A, 6 + n, "eta.updated", p50_s=value, p80_s=1.0)
        log.add(RUN_A, 6 + n, "eta.updated", "stats.describe", p50_s=1.0, p80_s=value)
    state, frames = run_fold(log.rows, plans)
    snap = frames[-1][2]
    assert (snap.runs[0].usd, snap.runs[0].eta_p50_s) == (0.0, None) and station(snap, "ledger").detail["used"] == 0.0
    assert agent(snap, "analyst").activities[0].eta_p50_s is None and state.counters()["studio_bad_events"] == 0
    log.add(RUN_A, 9, "llm.call", usd=p.MAX_NUMBER)                         # the largest number read
    assert live(log, plans).runs[0].usd == p.MAX_NUMBER


@pytest.mark.parametrize("error", [OverflowError, TypeError, KeyError])
def test_a_handler_that_raises_is_counted_and_the_run_keeps_what_it_had(monkeypatch, error):
    def broken(run, ev, plans) -> None:
        run.title, run.status = SENTINEL, SENTINEL                         # half done, then it fails
        run.acts.clear()
        raise error(SENTINEL)

    monkeypatch.setitem(p.HANDLERS, "step.progress", broken)
    s = SCENARIOS["two_concurrent_runs"]
    i = next(i for i, e in enumerate(s.events) if e.kind == "tool.call")
    bad = s.events[i].model_copy(update={"kind": "step.progress"})
    events = [*s.events[:i], bad, *s.events[i + 1:]]
    at_bad, _ = run_fold(events[:i + 1], s.plans)
    assert at_bad.last_seq(bad.run_id) == bad.seq and at_bad.counters()["studio_bad_events"] == 1     # read past, never again
    state, frames = run_fold(events, s.plans)
    assert state.counters()["studio_bad_events"] == 1 and state.last_seq(RUN_A) == max(e.seq for e in events if e.run_id == RUN_A)
    before, deltas, now = frames[i]
    check_step(before, deltas, now)
    assert deltas == ()
    end = frames[-1][2]
    assert [(r.run_id, r.status) for r in end.runs] == [(RUN_A, "completed"), (RUN_B, "running")]
    assert SENTINEL not in "".join(now.model_dump_json() for _, _, now in frames)
    same, none = p.fold(state, bad, s.plans)                                # P2 holds for it too
    assert same is state and none == ()


@EVERY
def test_folding_never_changes_the_state_it_was_given(name):
    s, state = SCENARIOS[name], p.EMPTY
    for event in s.events:
        was = p.snapshot(state, state.at, ALL) if state.at else None
        new = p.advance(state, event, s.plans)
        assert was is None or p.snapshot(state, state.at, ALL) == was
        state = new


def test_a_runs_state_and_its_snapshot_stay_bounded_however_long_it_runs():
    log, plans = running()
    step = "stats.describe"
    for n in range(300):                                                    # a step that cycles: windows, verdicts, flags
        t = 10 + 10 * n
        log.add(RUN_A, t, "step.ready", step, revision=1, attempt=1)
        log.add(RUN_A, t + 1, "step.started", step, revision=1, attempt=1, resource="batch")
        log.add(RUN_A, t + 2, "check.warn", step, check_id="stats.power")
        log.add(RUN_A, t + 3, "critic.verdict", step, status="pass")
        log.add(RUN_A, t + 4, "step.completed", step, revision=1, attempt=1, outputs=[])
    done = log.rows[-1].ts
    log.add(RUN_A, 3200, "check.pass", step, check_id="stats.power")

    def folded() -> p.StudioState:
        return functools.reduce(lambda state, e: p.advance(state, e, plans), log.rows, p.EMPTY)

    state = folded()
    run = state.runs[RUN_A]
    assert (run.transients, run.timed) == ([], []) and len(run.flags) == 1
    idle = agent(p.snapshot(state, state.at, ALL), "analyst")               # a dropped window still dates the idle state
    assert (idle.state, idle.since) == ("idle", done + ms(4000))

    log.add(RUN_A, 4000, "step.started", step, revision=1, attempt=1, resource="batch")
    for _ in range(200):                                                    # one attempt, the same check 200 times: one flag
        log.add(RUN_A, 4001, "check.warn", step, check_id="stats.power")
    assert [f.label for f in agent(p.snapshot(folded(), T + ms(4_001_000), ALL), "analyst").flags] == ["stats.power"]
    for n in range(200):                                                    # 200 checks: the newest MAX_FLAGS
        log.add(RUN_A, 4001, "check.warn", step, check_id=f"stats.check_{n + 200}")
    snap = p.snapshot(folded(), T + ms(4_001_000), ALL)
    flags = agent(snap, "analyst").flags
    assert len(flags) == p.MAX_FLAGS == len({f.label for f in flags}) and flags[-1].label == "stats.check_399"
    assert len(snap.model_copy(update={"transients": ()}).model_dump_json()) <= 24_000

    for n in range(40):                                                     # a map step's artifacts: five desk entries kept
        log.add(RUN_A, 4002, "artifact.registered", step, alias=sc.alias(RUN_A, step, f"o{n}"), kind="result.json")
    for n in range(40):                                                     # calls that never get a result: the newest 8 kept
        log.add(RUN_A, 4003, "tool.call", step, call_seq=n + 1, tool="sandbox.exec" if n < 39 else "noetrix.search", level="L1")
    state = folded()
    run = state.runs[RUN_A]
    assert len(run.desk) == 5 and sorted(run.acts[step].tools) == list(range(33, 41))
    analyst = agent(p.snapshot(state, state.at, ALL), "analyst")
    assert [c.alias.rpartition("/")[2] for c in analyst.desk] == ["o35", "o36", "o37", "o38", "o39"]
    assert analyst.activities[0].tool == "noetrix.search"                    # the newest call is the one shown


def test_over_the_flag_cap_check_flags_go_first_and_a_security_or_degradation_flag_never_goes():
    """The oldest check_warned first, then the oldest check_failed, then another kind; never injection_suspect or degraded."""
    log, plans = running()
    s = "stats.describe"

    def flags() -> list[tuple[str, str]]:
        return [(f.kind, f.label) for f in agent(live(log, plans), "analyst").flags]

    log.add(RUN_A, 6, "security.injection_suspect", s, call_seq=1, tool="web.fetch", sha256=sc.SHA, pattern="ignore_previous")
    log.add(RUN_A, 6, "step.degraded", s, degradation="noetrix_unavailable")
    for n in range(12):                                                     # rev_A/probe5.py part A
        log.add(RUN_A, 7 + n, "check.warn", s, check_id=f"stats.w{n}")
    kept = [("degraded", "noetrix_unavailable"), ("injection_suspect", "suspicious text ignored")]
    assert flags() == kept + [("check_warned", f"stats.w{n}") for n in range(2, 12)]
    log.add(RUN_A, 20, "step.retry", s, attempt=2)
    for n in range(12):
        log.add(RUN_A, 21 + n, "check.fail", s, check_id=f"stats.f{n}")
    assert flags() == kept + [("retrying", "retry 2/2")] + [("check_failed", f"stats.f{n}") for n in range(3, 12)]
    for n in range(12):
        log.add(RUN_A, 40 + n, "step.degraded", s, degradation=f"degradation_{n}")
    assert len(flags()) == 14 and {kind for kind, _ in flags()} == {"degraded", "injection_suspect"}


def test_a_revision_that_is_not_in_the_index_withholds_the_notes():
    """The current revision is not known (not yet readable, or it does not validate): no policy, so no note."""
    log, plans = running()
    log.add(RUN_A, 6, "step.progress", "stats.describe", revision=1, attempt=1, note="row 7: 4111")
    log.add(RUN_A, 7, "plan.revision_applied", revision=2, digest=sc.SHA, parent_revision=1)
    state, frames = run_fold(log.rows, plans)
    shown, (_, deltas, hidden) = frames[-2][2], frames[-1]
    assert agent(shown, "analyst").activities[0].note == "row 7: 4111"
    assert agent(hidden, "analyst").activities[0].note is None and "4111" not in hidden.model_dump_json()
    assert deltas and all("4111" not in d.model_dump_json() for d in deltas)
    assert state.counters()["studio_unplanned_events"] == 1 and state.noted() == frozenset()
    earlier, _ = run_fold(log.rows[:-1], plans)
    assert earlier.noted() == {RUN_A} and earlier.noted(frozenset({RUN_A})) == frozenset()
    local = sc.index(plans[RUN_A][1], sc.plan(RUN_A, sc.ONE_STEP, tier="T1", revision=2, policy="local_only"))
    assert run_fold(log.rows, local)[0].noted() == frozenset()


@pytest.mark.parametrize("two", ["local_only", "unknown"])
def test_a_note_is_kept_only_while_notes_may_show_so_a_looser_revision_brings_none_back(two):
    """Fail closed (rev_A/probe5.py part B): a note written under a revision that is local_only or not known is not kept,
    and a change to such a revision drops the notes kept, so a later cloud_ok revision shows neither."""
    revisions = [sc.plan(RUN_A, sc.AB_STEPS), sc.plan(RUN_A, sc.AB_STEPS, revision=3)]
    plans = sc.index(*revisions, *([sc.plan(RUN_A, sc.AB_STEPS, revision=2, policy="local_only")] if two == "local_only" else []))
    log = sc.Log()
    log.start(RUN_A, 0, "T2", title="x")
    log.add(RUN_A, 3, "run.planned", revision=1, digest=sc.SHA, reason="initial")
    log.add(RUN_A, 4, "step.started", "stats.test", revision=1, attempt=1, resource="batch")

    def note() -> str | None:
        return next(a.note for a in agent(live(log, plans), "analyst").activities if a.step_id == "stats.test")

    log.add(RUN_A, 5, "step.progress", "stats.test", note="before")
    assert note() == "before"
    log.add(RUN_A, 6, "plan.revision_applied", revision=2, digest=sc.SHA, parent_revision=1)
    log.add(RUN_A, 7, "step.progress", "stats.test", note="during: row 7 4111")
    assert note() is None
    log.add(RUN_A, 8, "plan.revision_applied", revision=3, digest=sc.SHA, parent_revision=2)
    assert note() is None and "4111" not in live(log, plans).model_dump_json()
    log.add(RUN_A, 9, "step.progress", "stats.test", note="after")
    assert note() == "after"


def test_blank_notes_drops_the_kept_notes_of_the_runs_named_and_nothing_else():
    s = SCENARIOS["two_concurrent_runs"]
    upto = next(i for i, e in enumerate(s.events) if e.kind == "check.warn")
    log = sc.Log()
    log.rows, log._ids = list(s.events[:upto + 1]), iter(range(900, 999))
    log._seqs.update({run: max(e.seq for e in log.rows if e.run_id == run) for run in (RUN_A, RUN_B)})
    for run in (RUN_A, RUN_B):
        log.add(run, 10.5, "step.progress", "stats.describe", revision=1, attempt=1, note=f"note of {run[-1]}")
    state = functools.reduce(lambda st, e: p.advance(st, e, s.plans), log.rows, p.EMPTY)

    def notes(st: p.StudioState) -> set[str | None]:
        return {a.note for a in agent(p.snapshot(st, st.at, ALL), "analyst").activities}

    assert notes(state) == {"note of A", "note of B"}
    blanked = p.blank_notes(state, {RUN_A, "run_01JZZZZZZZZZZZZZZZZZZZZZZZ"})
    assert notes(blanked) == {None, "note of B"} and notes(state) == {"note of A", "note of B"}     # pure: the old state stays
    assert blanked.last_seq(RUN_A) == state.last_seq(RUN_A) and blanked.at == state.at
    assert p.blank_notes(blanked, {RUN_A}) is blanked                       # nothing kept to drop: the same state


def test_a_gate_id_fits_its_pattern_and_a_title_and_a_note_are_cut_after_nfc():
    log, plans = running()
    for n, gate in enumerate(("SECRET row: alice 4111", SENTINEL, "gate_" + "a" * 26, "x" * 64)):
        log.add(RUN_A, 6 + n, "gate.opened", gate_id=gate, gate_kind="plan")
    assert station(live(log, plans), "owner").detail["gates"] == 0 and agent(live(log, plans), "planner").state == "idle"
    assert "SECRET" not in live(log, plans).model_dump_json() and SENTINEL not in live(log, plans).model_dump_json()
    log.add(RUN_A, 12, "step.progress", "stats.describe", note="\u0958" * 140)                 # NFC makes it 280
    note = agent(live(log, plans), "analyst").activities[0].note
    assert len(note) == 140 and note.endswith("\u2026")
    long = sc.Log()
    long.add(RUN_A, 0, "run.created", tier="T1", title="\ufb2c" * 500, project_id="demo-proj")   # NFC makes it 1,500
    chip = live(long, {}).runs[0]
    assert len(chip.title) == 120 and chip.title.endswith("\u2026")
    assert len(agent(live(long, {}, StudioScope(run_id=RUN_A)), "intake").activities[0].run_tag) == 120


WALK_KEYS = sorted(set(GOOD) | {"decided_by", "reason", "detail", "message", "name", "option", "feedback", "summary", "pattern",
                                "published_path", "default_option", "role", "resource", "basis", "profile", "origin", "actor"})


@pytest.mark.parametrize("policy", ["local_only", "cloud_ok"])
def test_p6_the_sentinel_in_any_key_of_any_kind_shows_only_in_the_note_and_never_under_local_only(policy):
    s = SCENARIOS["t2_ab_test"]
    plans = sc.index(sc.plan(RUN_A, sc.AB_STEPS, policy=policy, goal=SENTINEL))
    state, _ = run_fold(s.events[:14], plans)
    assert agent(p.snapshot(state, state.at, ALL), "analyst").state == "thinking"
    found = set()
    for kind in sorted(load_event_kinds()):
        for key in WALK_KEYS:
            for step in ("stats.test", None):
                row = s.events[13].model_copy(update={"id": 999, "seq": 15, "kind": kind, "step_id": step, "summary": SENTINEL,
                                                      "data": {key: SENTINEL}})
                new = p.advance(state, row, plans)
                if new.runs[RUN_A] != p.advance(state, row.model_copy(update={"data": {}}), plans).runs[RUN_A] \
                        and SENTINEL in p.snapshot(new, new.at, ALL).model_dump_json():
                    found.add((kind, key, step))
    assert found == ({("step.progress", "note", "stats.test")} if policy == "cloud_ok" else set())
    nested = ((("step.ready",), "step.queued", lambda v: {"reason": v}, "per_class"),    # shown only while it is queued
              ((), "step.failed", lambda v: {"error": {"failure": v, "message": "x"}}, "oom"),
              ((), "step.completed", lambda v: {"outputs": [{"name": "result", "alias": v}]},
               sc.alias(RUN_A, "stats.test", "result")))
    for before, kind, data, fits in nested:                                 # where a flat {key: value} cannot reach
        shown = []
        for value in (fits, SENTINEL):
            new = state
            for seq, (k, d) in enumerate([*((k, {"attempt": 1}) for k in before), (kind, data(value))], start=15):
                row = s.events[13].model_copy(update={"id": 900 + seq, "seq": seq, "kind": k, "step_id": "stats.test", "data": d})
                new = p.advance(new, row, plans)
            shown.append(p.snapshot(new, new.at, ALL).model_dump_json())
        assert fits in shown[0] and SENTINEL not in shown[1], kind


def test_p6_a_run_title_shows_in_the_chip_and_as_the_tag_of_its_own_scope_only():
    log = sc.Log()
    log.start(RUN_A, 0, "T2", title=SENTINEL)
    both = live(log, {})
    assert both.runs[0].title == SENTINEL and SENTINEL not in both.model_copy(update={"runs": ()}).model_dump_json()
    one = live(log, {}, StudioScope(run_id=RUN_A))
    assert {a.run_tag for x in one.agents for a in x.activities} == {SENTINEL}


def test_the_sandbox_service_as_the_tools_name_it_degrades_the_kernel_rack():
    for name in ("sandbox", "sandboxd"):
        log, plans = running()
        log.add(RUN_A, 6, "service.degraded", service=name, reason="disk_low")
        assert (station(live(log, plans), "kernels").state, station(live(log, plans), "kernels").label) == \
            ("degraded", "Kernels 0 \u00b7 degraded")
        log.add(RUN_A, 7, "service.recovered", service=name, reason="disk_low")
        assert station(live(log, plans), "kernels").state == "idle"


def test_an_auto_approved_t1_plan_stamps_nothing_and_the_planner_takes_no_part():
    """engine/gates.py: gate.opened, gate.decided by auto:gates.auto_approve and plan.revision_applied, no run.planned."""
    log, s = sc.Log(), "stats.describe"
    log.start(RUN_A, 0, "T1", title="x")
    log.add(RUN_A, 3, "gate.opened", gate_id=sc.GATE_1, gate_kind="plan", revision=1, owner_attempt=None, payload_sha256=sc.SHA)
    log.add(RUN_A, 3, "gate.decided", actor="system", gate_id=sc.GATE_1, gate_kind="plan", action="approve",
            decided_by="auto:gates.auto_approve", payload_sha256=sc.SHA)
    log.add(RUN_A, 3, "plan.revision_applied", revision=1, digest=sc.SHA, parent_revision=None)
    log.add(RUN_A, 4, "step.ready", s, revision=1, attempt=1)
    log.add(RUN_A, 5, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 9, "step.completed", s, revision=1, attempt=1, outputs=[])
    log.add(RUN_A, 10, "run.completed", status="completed")
    plans = SCENARIOS["t1_step"].plans
    _, frames = run_fold(log.rows, plans)
    kinds = {(t.kind, t.source, t.target) for _, _, now in frames for t in now.transients}
    assert kinds == {("envelope", "door", "intake"), ("handoff", "intake", "analyst")}
    assert [agent(now, "planner").state for _, _, now in frames[3:]] == ["idle"] * 6
    assert agent(frames[3][2], "planner").since == p.NEVER
    assert {a.agent for a in frames[-1][2].agents if a.state == "done"} == {"intake", "analyst"}
    owner = sc.Log()                                                       # the owner's own decision still stamps and counts
    owner.start(RUN_A, 0, "T1", title="x")
    owner.add(RUN_A, 3, "gate.opened", gate_id=sc.GATE_1, gate_kind="review")
    owner.add(RUN_A, 4, "gate.decided", gate_id=sc.GATE_1, gate_kind="review", action="approve", decided_by="owner:1")
    owner.add(RUN_A, 5, "run.completed", status="completed")
    assert [t.kind for t in p.project(owner.rows[:4], {}, T + ms(4000), ALL).transients] == ["gate_decided"]
    assert agent(live(owner, {}), "reporter").state == "done"


def test_a_drained_run_that_is_resumed_is_created_again_and_a_paused_one_runs():
    log = sc.Log()
    log.start(RUN_A, 0, "T1", title="x")
    log.add(RUN_A, 3, "run.cancelled", status="cancelled", reason="drained", resumable=True)
    log.add(RUN_A, 9, "run.resumed", status="created", reason="owner")
    assert live(log, {}).runs[0].status == "created"
    for said, shown in (("running", "running"), (SENTINEL, "running"), ("completed", "running"), (None, "running")):
        log.add(RUN_A, 10, "run.paused", status="paused")
        log.add(RUN_A, 11, "run.resumed", status=said)
        assert live(log, {}).runs[0].status == shown
