"""The Agent Studio's pure presence projector (docs/AGENT_STUDIO.md sections 4, 5 and 6; docs/contracts/M7.md section 9.1; M7-8).

Contract:
- `fold(state, event, plans)` folds one `core.events` row and answers the new state with the `StudioDelta`s of that step;
  `snapshot(state, at, scope)` renders a state at an instant; `project(events, plans, at, scope)` folds the events in
  `(run_id, seq)` order (P3) and renders. `apply_delta(snapshot, delta)` is section 9.1's: the snapshot at `delta.at` with
  `delta.cursor`, transients with `t + duration <= delta.at` dropped. `diff(before, after)` is the deltas between two
  snapshots of one scope; `tick` moves the instant without an event (a `done` window ends) and `drop_run` forgets a run
  (the service's 10 minutes): both answer deltas the same way. `advance` is `fold` without the rendering, for the service,
  which keeps a snapshot per scope and takes `diff` itself.
- Pure: no clock, no randomness, no I/O. The cursor stays "" in every snapshot and delta (M7-D21: the service numbers
  them). The state given to `fold` is never changed; a run's state is copied, then folded.
- A run's state is bounded by its plan, not by its history: at each of its events the transients and timed activities that
  ended by that event's `ts` are dropped (the end of a timed one is kept as the agent's idle mark); an agent keeps at most
  `MAX_DESK` desk entries per run (the oldest by `(ts, seq)` goes) and an activity at most `MAX_OPEN_CALLS` open tool calls
  (the lowest `call_seq` goes); a flag is kept once per (agent, kind, step, label). Over `MAX_FLAGS` flags in a run, the
  oldest `check_warned` goes first, then the oldest `check_failed`, then the oldest of another kind; `injection_suspect`
  and `degraded` never go (one per step, and one per step and degradation name). So `snapshot(state, at, ...)` and
  `project(events, ..., at, ...)` are for an `at` not earlier than the latest `ts` folded; the service's instant never is.
- One event never stops the room: a handler that raises on an event leaves the run as it was but for its `last_seq`, and
  the event is counted (`studio_bad_events`). A number is read only inside `[0, MAX_NUMBER]`.
- A run is folded by its own `seq`: an event whose `seq` is not above the run's last folded one is a no-op (P2), and
  everything an event changes lives in its run's state, so any interleaving of runs that keeps each run's seq order gives
  the same snapshot (P1). Tags, stations and the desks are derived across runs at `snapshot`, runs in the order of their
  `run.created` (ts, then run id).
- Deltas are the difference of the snapshots before and after a step, so applying them rebuilds the next snapshot. A step
  that changes nothing visible yields none (the instant alone is not a delta; the client drops an ended transient itself).
- P4: an agent's state is the highest-precedence state of its activities, else `idle`. P5: a transient, a `done` window
  (4 s), a `handing_off` (1.6 s) and the `blocked` left by a failed run (6 s) are in a snapshot exactly while
  `at` is in `[t, t + duration)`.
- P6: text leaves an event only through a closed word list or a pattern (tool names, model names, check ids, degradation
  names, gate kinds, artifact aliases and kinds, error classes, a kernel's egress host), plus step and run titles and the
  note, normalised (NFC) and then cut to 140. A value that does not fit is dropped or replaced by a fixed word; no
  summary, reason, message, argument or output is ever read.
- The note is withheld (None) unless the run's current plan revision is known and not `local_only`, and for every run
  in `withhold_notes` (the service passes the runs whose effective policy tightened; M7.md section 4, M7-D21). A run whose
  `plan.revision_applied` names a revision that is not in `plans` has no known policy from then on: withheld.
  `StudioState.noted(withhold_notes)` is the runs whose notes a snapshot shows. Fail closed: a `step.progress` note is
  kept only while the run's policy is `cloud_ok` or `redacted`, and a revision whose policy is neither (or is not known)
  drops every note the run kept, so a later looser revision shows only notes written after it. `blank_notes(state, runs)`
  drops the notes kept for runs (the service calls it at `withhold` and at `release`).
- Known limit: an auto-approved plan gate (engine/gates.py) shows the planner `waiting_owner` (and the owner station
  `attention`) from its `gate.opened` to its `gate.decided`, written back to back: `gate.opened` carries nothing that tells
  the auto branch apart.
- P7: `HANDLERS` and `NO_EFFECT` together hold every kind of `events/kinds.d` (a test walks them). A kind in neither is
  ignored and counted (`studio_unknown_kinds`); a step event whose step is in no known plan revision is counted
  (`studio_unplanned_events`); an event of a run whose `run.created` was not folded is counted (`studio_orphan_events`).
- The plan a run shows is the revision its last `run.planned` or `plan.revision_applied` named, read from `plans`
  (run id -> revision -> `PlanRevision`) when that event is folded and never ahead of it, so a live fold and a replay agree.
  Hence a T1 run's handoff from intake goes out at `run.planned`, when the compiled step is known.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, get_args

from ds_agents.payloads import cut_chars
from ds_agents.plan.ir import (
    ALIAS,
    CHECK_ID,
    GATE_ID,
    NAME,
    PROJECT_ID,
    TOOL_NAME,
    AgentId,
    ArtifactKind,
    GateKind,
    PlanRevision,
    Tier,
)
from ds_agents.studio.models import (
    Activity,
    AgentPresence,
    ArtifactChip,
    Flag,
    PresenceState,
    RunChip,
    StationId,
    StationState,
    StudioDelta,
    StudioScope,
    StudioSnapshot,
    Transient,
)

if TYPE_CHECKING:
    from ds_agents.events.listen import EventRow

__all__ = ["EMPTY", "HANDLERS", "NO_EFFECT", "PlanIndex", "StudioState", "advance", "apply_delta", "blank_notes", "diff",
           "drop_run", "fold", "project", "snapshot", "tag", "tick"]

PlanIndex = Mapping[str, Mapping[int, PlanRevision]]           # run id -> revision -> the plan

AGENTS: tuple[str, ...] = get_args(AgentId)
STATIONS: tuple[str, ...] = get_args(StationId)
RANK = {state: n for n, state in enumerate(get_args(PresenceState))}        # AGENT_STUDIO section 4's precedence
NEVER = datetime(1970, 1, 1, tzinfo=UTC)                       # `since` of an agent that was never active in scope

ENVELOPE_MS, HANDOFF_MS, VERDICT_MS, DELIVERY_MS = 1200, 1600, 3000, 2400   # AGENT_STUDIO sections 4, 5 and 9
GATE_DECIDED_MS, CHECK_FLAG_MS, DONE_MS, BLOCKED_AFTER_END_MS = 1500, 3000, 4000, 6000
MAX_FLAGS = 12                # ponytail: a run's flags over this drop check flags first; a count per kind if a sheet needs more
MAX_DESK = 5                  # desk entries kept per agent and run: the five a sheet shows
MAX_OPEN_CALLS = 8            # open tool calls kept per activity: the newest call_seq
MAX_NUMBER = 1e12             # a usd or a second count above this is not one: sums stay finite
_NOTES_OK = ("cloud_ok", "redacted")
_EVICTED_FIRST = {"check_warned": 0, "check_failed": 1}         # over MAX_FLAGS; then any other kind but these two:
_NEVER_EVICTED = ("injection_suspect", "degraded")

_MODEL = r"[a-z0-9][a-z0-9_.:/@-]{0,79}"
_PROVIDER = r"[a-z][a-z0-9_.-]{0,63}"
_KERNEL = r"[a-z0-9_.:-]{1,64}"
_HOST = r"[a-z0-9.-]{1,253}"
_GATE_ACTIONS = ("approve", "edit", "reject", "choose")
_VERDICTS = ("pass", "revise", "fail", "attention", "unreviewed")
_ROUTES = {"noetrix": "vault", "vault": "vault", "argus": "window", "web": "window"}
# tools/sandbox_tools.py emits service "sandbox"; AGENT_STUDIO.md:182 says "sandboxd": both light the rack
_SERVICE_STATION = {"noetrix": "vault", "argus": "window", "sandbox": "kernels", "sandboxd": "kernels"}
_NOT_STEPS = ("phase", "gate", "question")


# --- the state ---------------------------------------------------------------------------------------------------------------


@dataclass
class _Act:
    """One step of the run's plan, a run phase, an open gate or an open question."""

    key: str
    kind: str                                   # a StepKind, or "phase", "gate", "question"
    title: str
    since: datetime
    agent: str | None = None
    station: str | None = None                  # a service step's station (agent None)
    step_id: str | None = None
    desk: str | None = None
    status: str = "pending"                     # pending, queued, running, blocked, done, skipped
    attempt: int = 1
    max_attempts: int = 1
    feeds: tuple[tuple[str, str | None], ...] = ()     # per input bound to a step: (the producer step, its output's kind)
    deps: tuple[str, ...] = ()                  # the feeding steps, then depends_on
    outputs: dict[str, str] = field(default_factory=dict)          # name -> artifact kind
    tools: dict[int, tuple[str, bool]] = field(default_factory=dict)   # open calls: call_seq -> (tool, L3 or above)
    model: str | None = None
    provider: str | None = None
    note: str | None = None
    reason: str | None = None
    gate_id: str | None = None
    route: str | None = None                    # the station a knowledge step turned to
    eta: tuple[float, float] | None = None


@dataclass(frozen=True)
class _Timed:
    """An activity that lasts `ms` from `start`: a `done` window, a `handing_off`, the `blocked` a failed run leaves."""

    agent: str
    start: datetime
    ms: int
    state: str
    title: str
    step_id: str | None = None
    desk: str | None = None
    reason: str | None = None
    targets: tuple[str, ...] = ()


@dataclass
class _Run:
    run_id: str
    last_seq: int = 0
    created: bool = False
    first_ts: datetime = NEVER
    title: str = ""
    tier: str = "T1"                            # set by run.created before the run is ever shown
    project: str | None = None
    status: str = "created"
    ended_at: datetime | None = None
    pause: tuple[str, datetime] | None = None   # (by_owner | quota, since)
    revision: int | None = None
    policy: str | None = None                   # the current revision's data_policy; None: not known
    cap_usd: float | None = None
    usd: float = 0.0
    eta: tuple[float, float] | None = None
    locked: bool = False
    acts: dict[str, _Act] = field(default_factory=dict)
    timed: list[_Timed] = field(default_factory=list)
    transients: list[Transient] = field(default_factory=list)
    flags: list[tuple[str, Flag]] = field(default_factory=list)
    desk: dict[str, tuple[str, str, datetime, int]] = field(default_factory=dict)   # alias -> (agent, kind, ts, seq)
    banners: list[str] = field(default_factory=list)
    degraded: dict[str, datetime] = field(default_factory=dict)    # service -> since
    kernels: dict[str, str] = field(default_factory=dict)
    egress: dict[str, str] = field(default_factory=dict)
    budget: str | None = None                   # warning_80 | exhausted
    argus_stage: str | None = None
    evidence: int = 0
    participants: list[str] = field(default_factory=list)
    idle_marks: dict[str, datetime] = field(default_factory=dict)
    unknown_kinds: int = 0
    unplanned: int = 0
    orphans: int = 0
    bad_events: int = 0


@dataclass(frozen=True)
class StudioState:
    """What `fold` carries between events. Opaque but for `at`, `last_seq` and `counters`."""

    runs: Mapping[str, _Run] = field(default_factory=dict)
    at: datetime | None = None                  # the latest instant folded or ticked

    def last_seq(self, run_id: str) -> int:
        """The run's last folded seq, 0 for a run not folded: the service's per-run cursor (M7.md section 9.2)."""
        run = self.runs.get(run_id)
        return 0 if run is None else run.last_seq

    def noted(self, withhold_notes: frozenset[str] = frozenset()) -> frozenset[str]:
        """The runs whose notes a snapshot shows: the current plan revision known and not `local_only`, not withheld."""
        return frozenset(key for key, run in self.runs.items() if run.policy in _NOTES_OK and key not in withhold_notes)

    def counters(self) -> dict[str, int]:
        runs = self.runs.values()
        return {"studio_unknown_kinds": sum(r.unknown_kinds for r in runs),
                "studio_unplanned_events": sum(r.unplanned for r in runs),
                "studio_orphan_events": sum(r.orphans for r in runs),
                "studio_bad_events": sum(r.bad_events for r in runs)}


EMPTY = StudioState()
EVERY_RUN = StudioScope()                      # both fields None: every run folded


# --- reading an event's data: a typed value or nothing (P6) ------------------------------------------------------------------


def _text(data: Mapping[str, Any], key: str, pattern: str | None = None, limit: int = 200) -> str | None:
    value = data.get(key)
    if not isinstance(value, str) or not value or len(value) > limit:
        return None
    return value if pattern is None or re.fullmatch(pattern.strip("^$"), value) is not None else None


def _word(data: Mapping[str, Any], key: str, words: tuple[str, ...]) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value in words else None


def _num(data: Mapping[str, Any], key: str) -> float | None:
    value = data.get(key)
    if isinstance(value, str) and re.fullmatch(r"[0-9]+(\.[0-9]+)?", value):          # a ledger's fixed-point string
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= MAX_NUMBER:   # NaN, inf and an
        return None                                                 # int beyond a float's range fail the comparison too
    return float(value)


def _int(data: Mapping[str, Any], key: str, default: int = 1) -> int:
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value < 2**31 else default


def _station_of_tool(tool: str | None) -> str | None:
    if tool is None:
        return None
    if tool.startswith("sandbox."):
        return "kernels"
    if tool.startswith("noetrix."):
        return "vault"
    return "window" if tool.startswith(("argus.", "web.")) else None


# --- small state changes -----------------------------------------------------------------------------------------------------


def _transient(run: _Run, ev: EventRow, kind: str, source: str | None, target: str | None, label: str, ms: int,
               kinds: tuple[str, ...] = ()) -> None:
    n = sum(1 for t in run.transients if t.id.startswith(f"{ev.id}:"))
    run.transients.append(Transient(id=f"{ev.id}:{n}", kind=kind, run_id=run.run_id, source=source, target=target,
                                    artifact_kinds=kinds, label=label, at=ev.ts, duration_ms=ms))


def _mark(run: _Run, agent: str | None, ts: datetime) -> None:
    if agent is not None:
        run.idle_marks[agent] = max(ts, run.idle_marks.get(agent, ts))


def _took_part(run: _Run, agent: str | None) -> None:
    if agent is not None and agent not in run.participants:
        run.participants.append(agent)


def _phase(run: _Run, ev: EventRow, name: str, agent: str, title: str) -> None:
    run.acts[f"phase:{name}"] = _Act(key=f"phase:{name}", kind="phase", title=title, since=ev.ts, agent=agent, status="running")
    _took_part(run, agent)


def _end_phase(run: _Run, ev: EventRow, name: str) -> None:
    act = run.acts.pop(f"phase:{name}", None)
    if act is not None and act.agent is not None:
        run.timed.append(_Timed(act.agent, ev.ts, DONE_MS, "done", act.title))
        _mark(run, act.agent, ev.ts)


def _handoff(run: _Run, ev: EventRow, source_act: _Act | None, source: str | None, target: str | None,
             kind: str | None, label: str) -> None:
    if source is None or target is None or source == target:
        return
    _transient(run, ev, "handoff", source, target, label, HANDOFF_MS, (kind,) if kind else ())
    if source in AGENTS:
        act = source_act
        run.timed.append(_Timed(source, ev.ts, HANDOFF_MS, "handing_off", act.title if act else "Handing off",
                                step_id=act.step_id if act else None, desk=act.desk if act else None, targets=(target,)))


def _step(run: _Run, ev: EventRow, *, count: bool = True) -> _Act | None:
    act = run.acts.get(ev.step_id) if ev.step_id else None
    if act is None or act.kind in _NOT_STEPS:
        run.unplanned += count
        return None
    return act


def _where(act: _Act | None) -> str | None:
    return None if act is None else act.agent or act.station


def _token(run: _Run, ev: EventRow, agent: str | None, alias: str | None, kind: str | None) -> None:
    if agent is not None and alias is not None and kind in get_args(ArtifactKind):
        run.desk[alias] = (agent, kind, ev.ts, ev.seq)
        mine = [(ts, seq, key) for key, (owner, _, ts, seq) in run.desk.items() if owner == agent]
        if len(mine) > MAX_DESK:                                    # the oldest by (ts, seq): the one a sheet no longer shows
            del run.desk[min(mine)[2]]


def _flag(run: _Run, ev: EventRow, agent: str | None, kind: str, label: str, *, replace_kind: bool = False) -> None:
    if agent is None:
        return
    if replace_kind:
        run.flags = [(a, f) for a, f in run.flags if not (f.kind == kind and f.step_id == ev.step_id)]
    if any(a == agent and (f.kind, f.step_id, f.label) == (kind, ev.step_id, label) for a, f in run.flags):
        return                                                      # the same check again: the flag it has
    run.flags.append((agent, Flag(kind=kind, label=label, run_id=run.run_id, step_id=ev.step_id, since=ev.ts)))
    evictable = [(_EVICTED_FIRST.get(f.kind, 2), n) for n, (_, f) in enumerate(run.flags) if f.kind not in _NEVER_EVICTED]
    if len(run.flags) > MAX_FLAGS and evictable:                    # one in, at most one out
        del run.flags[min(evictable)[1]]


def _load_plan(run: _Run, ev: EventRow, plan: PlanRevision) -> None:
    """The run's plan view is `plan`: every step is an activity; what a step already did is kept."""
    run.policy, run.cap_usd, run.tier = plan.data_policy, plan.budgets.usd, plan.tier
    kinds = {step.id: {o.name: o.kind for o in step.outputs} for step in plan.steps}
    kept = {key: act for key, act in run.acts.items() if act.kind in _NOT_STEPS}
    steps: dict[str, _Act] = {}
    for step in plan.steps:
        sources = [b.source.rpartition(".") for b in step.inputs if not b.source.startswith("run.")]
        feeds = tuple((head, kinds.get(head, {}).get(name)) for head, _, name in sources)
        station = None if step.agent else ("owner" if step.kind == "gate" else _station_of_tool(step.tool) or "dag_board")
        fresh = _Act(key=step.id, kind=step.kind, title=step.title, since=ev.ts, agent=step.agent, station=station,
                     step_id=step.id, desk=step.desk, max_attempts=step.retry.max_attempts, feeds=feeds,
                     deps=tuple(dict.fromkeys([head for head, _ in feeds] + list(step.depends_on))), outputs=kinds[step.id])
        old = run.acts.get(step.id)
        if old is not None and old.kind not in _NOT_STEPS:
            fresh = replace(fresh, status=old.status, since=old.since, attempt=old.attempt, tools=old.tools, model=old.model,
                            provider=old.provider, note=old.note, reason=old.reason, route=old.route, eta=old.eta)
        steps[step.id] = fresh
    run.acts = steps | kept


# --- the handlers: AGENT_STUDIO section 5, row by row ------------------------------------------------------------------------

Plans = Mapping[int, PlanRevision]


def _run_created(run: _Run, ev: EventRow, plans: Plans) -> None:
    if run.created:
        return
    run.created, run.first_ts = True, ev.ts
    run.title = cut_chars(unicodedata.normalize("NFC", _text(ev.data, "title", limit=10_000) or ""), 120)
    run.tier = _word(ev.data, "tier", get_args(Tier)) or run.tier
    run.project = _text(ev.data, "project_id", PROJECT_ID)
    _phase(run, ev, "classify", "intake", "Reading the request")
    _transient(run, ev, "envelope", "door", "intake", "request", ENVELOPE_MS)


def _run_classified(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.tier = _word(ev.data, "tier", get_args(Tier)) or run.tier
    _end_phase(run, ev, "classify")
    if run.tier == "T0":
        _phase(run, ev, "answer", "intake", "Answering")
    elif run.tier in ("T2", "T3"):
        _handoff(run, ev, None, "intake", "planner", None, "request")
        _phase(run, ev, "plan", "planner", "Drafting the plan")


def _plan_applied(run: _Run, ev: EventRow, plans: Plans) -> None:           # run.planned, plan.revision_applied
    _end_phase(run, ev, "plan")
    first = run.revision is None
    run.revision = _int(ev.data, "revision", 0) or run.revision
    plan = plans.get(run.revision) if run.revision else None
    if plan is None:
        run.unplanned += 1
        run.policy = None                                           # the current revision is not known: notes withheld
    else:
        _load_plan(run, ev, plan)
    if run.policy not in _NOTES_OK:                                 # fail closed: a note kept from before never shows again
        for act in run.acts.values():
            act.note = None
    if plan is not None and first and run.tier == "T1":                     # no planner: intake hands to the compiled step
        target = next((s.agent for s in plan.steps if s.agent), None)
        _handoff(run, ev, None, "intake", target, None, "request")


def _plan_proposed(run: _Run, ev: EventRow, plans: Plans) -> None:
    _end_phase(run, ev, "plan")


def _plan_locked(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.locked = True


def _gate_opened(run: _Run, ev: EventRow, plans: Plans) -> None:
    gate_id = _text(ev.data, "gate_id", GATE_ID, 64)
    if gate_id is None:
        return
    kind, step = _word(ev.data, "gate_kind", get_args(GateKind)), _step(run, ev, count=False)
    agent = (step.agent if step else None) or ("reporter" if kind in ("review", "report") else "planner")
    run.acts[f"gate:{gate_id}"] = _Act(
        key=f"gate:{gate_id}", kind="gate", title=step.title if step else "Gate", since=ev.ts, agent=agent, gate_id=gate_id,
        step_id=step.step_id if step else None, desk=step.desk if step else None, reason=f"gate:{kind}" if kind else "gate")


def _gate_closed(label: str | None) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        act = run.acts.pop(f"gate:{ev.data.get('gate_id')}", None) if isinstance(ev.data.get("gate_id"), str) else None
        if act is None:                                             # not open: gate.expired already stamped it
            return
        decided_by = ev.data.get("decided_by")
        if isinstance(decided_by, str) and decided_by.startswith("auto:"):
            return                                                  # engine/gates.py's auto-approval: no stamp, nobody took part
        _took_part(run, act.agent)
        _mark(run, act.agent, ev.ts)
        if label != "":
            _transient(run, ev, "gate_decided", act.agent, "owner", label or _word(ev.data, "action", _GATE_ACTIONS) or "decided",
                       GATE_DECIDED_MS)
    return handler


def _question_asked(run: _Run, ev: EventRow, plans: Plans) -> None:
    question = _text(ev.data, "question_id", limit=128)
    if question is None:
        return
    step = _step(run, ev, count=False)
    asker = ev.actor.removeprefix("agent:") if ev.actor.startswith("agent:") else None
    agent = asker if asker in AGENTS else (step.agent if step else None) or "intake"      # nobody's: the front desk's
    run.acts[f"question:{question}"] = _Act(
        key=f"question:{question}", kind="question", title=step.title if step else "Question", since=ev.ts, agent=agent,
        step_id=step.step_id if step else None, desk=step.desk if step else None, reason="question")
    _took_part(run, agent)


def _question_settled(run: _Run, ev: EventRow, plans: Plans) -> None:
    question = ev.data.get("question_id")
    act = run.acts.pop(f"question:{question}", None) if isinstance(question, str) else None
    if act is not None:
        _mark(run, act.agent, ev.ts)


def _step_ready(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is None:
        return
    act.status, act.since, act.attempt, act.reason, act.tools = "queued", ev.ts, _int(ev.data, "attempt"), None, {}
    if act.attempt == 1:                                            # a retry reads the same inputs: no second parcel
        for producer, kind in act.feeds:
            source = run.acts.get(producer)
            _handoff(run, ev, source, _where(source), _where(act), kind, kind or "artifact")


def _step_queued(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is not None:
        act.reason = _text(ev.data, "reason", NAME, 64)


def _step_started(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is None:
        return
    act.status, act.since, act.attempt, act.reason, act.tools = "running", ev.ts, _int(ev.data, "attempt"), None, {}
    run.flags = [(a, f) for a, f in run.flags if f.step_id != act.step_id or f.kind == "degraded"]   # a new attempt
    _took_part(run, act.agent)


def _step_completed(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is None:
        return
    act.status, act.tools, act.reason = "done", {}, None
    _mark(run, act.agent, ev.ts)
    if act.agent is not None:
        run.timed.append(_Timed(act.agent, ev.ts, DONE_MS, "done", act.title, step_id=act.step_id, desk=act.desk))
    outputs = ev.data.get("outputs")
    for output in outputs if isinstance(outputs, list | tuple) else ():
        if isinstance(output, Mapping) and isinstance(output.get("name"), str):
            _token(run, ev, act.agent, _text(output, "alias", ALIAS, 400), act.outputs.get(output["name"]))


def _step_failed(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is None:
        return
    error = ev.data.get("error")
    act.status, act.since, act.tools = "blocked", ev.ts, {}
    act.reason = (_text(error, "failure", NAME, 64) if isinstance(error, Mapping) else None) or "failed"


def _step_gone(run: _Run, ev: EventRow, plans: Plans) -> None:              # step.skipped, step.cancelled: silently
    act = _step(run, ev)
    if act is not None:
        act.status, act.tools, act.reason = "skipped", {}, None
        _mark(run, act.agent, ev.ts)


def _step_retry(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is not None:
        _flag(run, ev, act.agent, "retrying", f"retry {_int(ev.data, 'attempt')}/{act.max_attempts}", replace_kind=True)


def _step_degraded(run: _Run, ev: EventRow, plans: Plans) -> None:
    name = _text(ev.data, "degradation", NAME, 64)
    if name is None:
        return
    if name not in run.banners:
        run.banners.append(name)
    act = _step(run, ev)
    if act is not None:
        _flag(run, ev, act.agent, "degraded", name)


def _step_progress(run: _Run, ev: EventRow, plans: Plans) -> None:
    act, note = _step(run, ev), _text(ev.data, "note", limit=10_000)
    if act is not None and note is not None and run.policy in _NOTES_OK:  # kept only while notes may show (fail closed)
        act.note = cut_chars(unicodedata.normalize("NFC", note), 140)     # NFC first: it can lengthen a text


def _llm_call(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.usd += _num(ev.data, "usd") or 0.0
    act = _step(run, ev, count=False)
    if act is not None:
        act.model = _text(ev.data, "served_model", _MODEL) or act.model
        act.provider = _text(ev.data, "provider", _PROVIDER) or act.provider


def _tool_call(run: _Run, ev: EventRow, plans: Plans) -> None:
    act, tool = _step(run, ev), _text(ev.data, "tool", TOOL_NAME, 128)
    if act is not None and tool is not None and act.status == "running":
        act.tools[_int(ev.data, "call_seq")] = (tool, ev.data.get("level") in ("L3", "L4"))
        if len(act.tools) > MAX_OPEN_CALLS:                         # a call that never got its result: the oldest goes
            del act.tools[min(act.tools)]


def _tool_result(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev)
    if act is not None:
        act.tools.pop(_int(ev.data, "call_seq"), None)


def _check(kind: str) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        act = _step(run, ev)
        if act is None or act.agent is None:
            return
        label = _text(ev.data, "check_id", CHECK_ID, 128) or "check"
        _flag(run, ev, act.agent, kind, label)
        _transient(run, ev, "check_flag", None, act.agent, label, CHECK_FLAG_MS)
    return handler


def _critic_verdict(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev, count=False)
    targets = _review_targets(run, act) if act is not None else ()
    flags, cut = ev.data.get("flags"), ev.data.get("cut_numbers")
    label = _word(ev.data, "status", _VERDICTS) or "verdict"
    for values, one, many in ((flags, "flag", "flags"), (cut, "number cut", "numbers cut")):       # counts, never the text
        if isinstance(values, list | tuple) and values:
            label += f" · {len(values)} {one if len(values) == 1 else many}"
    _transient(run, ev, "verdict", "critic", targets[0] if targets else None, label, VERDICT_MS)


def _injection_suspect(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev, count=False)
    if act is not None:
        _flag(run, ev, act.agent, "injection_suspect", "suspicious text ignored", replace_kind=True)


def _route_decided(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev, count=False)
    if act is not None:
        act.route = _ROUTES.get(ev.data.get("route")) if isinstance(ev.data.get("route"), str) else None


def _evidence_added(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.evidence += 1
    act = _step(run, ev, count=False)
    _token(run, ev, (act.agent if act else None) or "researcher", _text(ev.data, "alias", ALIAS, 400), "evidence.json")


def _knowledge_conflict(run: _Run, ev: EventRow, plans: Plans) -> None:
    act = _step(run, ev, count=False)
    _transient(run, ev, "check_flag", None, (act.agent if act else None) or "researcher", "conflict between sources",
               CHECK_FLAG_MS)


def _argus_progress(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.argus_stage = _text(ev.data, "stage", NAME, 40) or run.argus_stage


def _artifact_registered(run: _Run, ev: EventRow, plans: Plans) -> None:
    alias = _text(ev.data, "alias", ALIAS, 400)
    act = _step(run, ev, count=False) or (run.acts.get(alias.split("/")[4]) if alias else None)
    kind = ev.data.get("kind")
    _token(run, ev, act.agent if act else None, alias, kind if isinstance(kind, str) else None)


def _artifact_published(run: _Run, ev: EventRow, plans: Plans) -> None:
    alias = _text(ev.data, "alias", ALIAS, 400)
    known = run.desk.get(alias) if alias else None
    _transient(run, ev, "delivery", "reporter", "owner", alias or "deliverable", DELIVERY_MS, (known[1],) if known else ())


def _budget(level: str) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        run.budget = "exhausted" if "exhausted" in (level, run.budget) else level
    return handler


def _eta_updated(run: _Run, ev: EventRow, plans: Plans) -> None:
    p50, p80 = _num(ev.data, "p50_s"), _num(ev.data, "p80_s")
    if p50 is None or p80 is None:
        return
    act = _step(run, ev, count=False)
    if act is not None:
        act.eta = (p50, p80)
    else:
        run.eta = (p50, p80)


def _kernel(state: str | None) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        kernel = _text(ev.data, "kernel_id", _KERNEL)
        if kernel is None:                                          # a cell queued before it has a kernel: nothing to light
            return
        if state is None:
            run.kernels.pop(kernel, None)
            run.egress.pop(kernel, None)
        else:
            run.kernels[kernel] = state
    return handler


def _sandbox_egress(run: _Run, ev: EventRow, plans: Plans) -> None:
    kernel, host = _text(ev.data, "kernel_id", _KERNEL), _text(ev.data, "host", _HOST, 253)
    if kernel is not None and host is not None:
        run.kernels.setdefault(kernel, "idle")
        run.egress[kernel] = host


def _service_degraded(run: _Run, ev: EventRow, plans: Plans) -> None:
    service = _text(ev.data, "service", NAME, 64)
    if service is not None:
        run.degraded.setdefault(service, ev.ts)


def _service_recovered(run: _Run, ev: EventRow, plans: Plans) -> None:
    run.degraded.pop(ev.data.get("service") if isinstance(ev.data.get("service"), str) else "", None)


def _run_status(status: str, pause: str | None = None, *,
                said: tuple[str, ...] = ()) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        run.status, run.ended_at = _word(ev.data, "status", said) or status, None
        run.pause = (pause, ev.ts) if pause else None
    return handler


def _run_ended(status: str) -> Callable[[_Run, EventRow, Plans], None]:
    def handler(run: _Run, ev: EventRow, plans: Plans) -> None:
        if run.ended_at is not None:
            return
        run.status, run.ended_at, run.pause = status, ev.ts, None
        for act in list(run.acts.values()):
            _mark(run, act.agent, ev.ts)
            act.tools = {}
            if act.kind in _NOT_STEPS:
                del run.acts[act.key]
            elif act.status == "blocked" and act.agent is not None and status != "completed":
                run.timed.append(_Timed(act.agent, ev.ts, BLOCKED_AFTER_END_MS, "blocked", act.title, step_id=act.step_id,
                                        desk=act.desk, reason=act.reason))
        for agent in run.participants if status == "completed" else ():     # every agent that took part shows done
            run.timed.append(_Timed(agent, ev.ts, DONE_MS, "done", "Delivered"))
            _mark(run, agent, ev.ts)
    return handler


HANDLERS: Mapping[str, Callable[[_Run, EventRow, Plans], None]] = {
    "run.created": _run_created,
    "run.classified": _run_classified,
    "run.planned": _plan_applied,
    "plan.revision_applied": _plan_applied,
    "plan.revision_proposed": _plan_proposed,
    "plan.locked": _plan_locked,
    "run.started": _run_status("running"),              # the chip's status only
    "run.paused": _run_status("paused", "by_owner"),
    "run.paused_quota": _run_status("paused_quota", "quota"),
    "run.resumed": _run_status("running", said=("created", "running")),
    "run.completed": _run_ended("completed"),
    "run.failed": _run_ended("failed"),
    "run.cancelled": _run_ended("cancelled"),
    "gate.opened": _gate_opened,
    "gate.decided": _gate_closed(None),
    "gate.expired": _gate_closed("expired"),
    "gate.cancelled": _gate_closed(""),                 # cleared without a stamp
    "question.asked": _question_asked,
    "question.answered": _question_settled,
    "question.defaulted": _question_settled,
    "question.cancelled": _question_settled,
    "step.ready": _step_ready,
    "step.queued": _step_queued,
    "step.started": _step_started,
    "step.completed": _step_completed,
    "step.failed": _step_failed,
    "step.skipped": _step_gone,
    "step.cancelled": _step_gone,
    "step.retry": _step_retry,
    "step.degraded": _step_degraded,
    "step.progress": _step_progress,
    "llm.call": _llm_call,
    "tool.call": _tool_call,
    "tool.result": _tool_result,
    "check.warn": _check("check_warned"),
    "check.fail": _check("check_failed"),
    "critic.verdict": _critic_verdict,
    "security.injection_suspect": _injection_suspect,
    "knowledge.route_decided": _route_decided,
    "knowledge.evidence_added": _evidence_added,
    "knowledge.conflict": _knowledge_conflict,
    "knowledge.argus_progress": _argus_progress,
    "artifact.registered": _artifact_registered,
    "artifact.published": _artifact_published,
    "budget.warning_80": _budget("warning_80"),
    "budget.exhausted": _budget("exhausted"),
    "eta.updated": _eta_updated,
    "sandbox.kernel_started": _kernel("idle"),
    "sandbox.queued": _kernel("queued"),
    "sandbox.oom": _kernel("oom"),
    "sandbox.timeout": _kernel("timeout"),
    "sandbox.reaped": _kernel(None),
    "sandbox.egress": _sandbox_egress,
    "service.degraded": _service_degraded,
    "service.recovered": _service_recovered,
}

# Kinds with no presence: AGENT_STUDIO.md:187's (run.started only sets the chip's status, above), run.forked (the new run's
# own run.created gives it its tag), plan.deviation (written once the owner has acknowledged: its gate already showed
# `gate:deviation`), check.pass, and the engine's bookkeeping kinds of M2b, M3b and M4b.
NO_EFFECT: frozenset[str] = frozenset({
    "run.draining", "budget.reserved", "run.forked", "run.fenced", "run.claimed", "call.reissued_uncommitted",
    "step.slot_acquired", "step.continued", "step.quota_wait", "tool.refused", "check.pass", "plan.deviation",
    "sandbox.measurement_invalid", "sandbox.cpu_unattributed", "hook.fired", "hook.paused",
    "data.rows_viewed"})                 # M7 section 32.9: the owner viewed rows; no agent or station changes


# --- fold --------------------------------------------------------------------------------------------------------------------


def _own(old: _Run | None, event: EventRow) -> _Run:
    """A copy of the run's state for this event to change: the containers and the activities are new, the frozen values in
    them shared. What ended by the event's `ts` is dropped (a timed activity's end stays as the agent's idle mark)."""
    if old is None:
        return _Run(event.run_id, last_seq=event.seq)
    run = replace(
        old, last_seq=event.seq, acts={key: replace(act, tools=dict(act.tools)) for key, act in old.acts.items()},
        timed=[], transients=[t for t in old.transients if t.at + timedelta(milliseconds=t.duration_ms) > event.ts],
        flags=list(old.flags), desk=dict(old.desk), banners=list(old.banners), degraded=dict(old.degraded),
        kernels=dict(old.kernels), egress=dict(old.egress), participants=list(old.participants),
        idle_marks=dict(old.idle_marks))
    for timed in old.timed:
        end = timed.start + timedelta(milliseconds=timed.ms)
        if end > event.ts:
            run.timed.append(timed)
        else:
            _mark(run, timed.agent, end)
    return run


def _fold(state: StudioState, event: EventRow, plans: PlanIndex) -> StudioState:
    old = state.runs.get(event.run_id)
    if old is not None and event.seq <= old.last_seq:              # P2: redelivered
        return state
    run = _own(old, event)
    handler = HANDLERS.get(event.kind)
    if event.kind in NO_EFFECT:
        pass
    elif handler is None:
        run.unknown_kinds += 1
    elif not run.created and event.kind != "run.created":
        run.orphans += 1
    else:
        try:
            handler(run, event, plans.get(event.run_id, {}))
        except Exception:                                           # one event's data never stops the room: counted
            run = _own(old, event)
            run.bad_events += 1
    return StudioState({**state.runs, event.run_id: run}, event.ts if state.at is None else max(state.at, event.ts))


def _step_deltas(state: StudioState, new: StudioState, scope: StudioScope,
                 withhold_notes: frozenset[str]) -> tuple[StudioDelta, ...]:
    if new.at is None:
        return ()
    before = snapshot(state, new.at if state.at is None else state.at, scope, withhold_notes=withhold_notes)
    return diff(before, snapshot(new, new.at, scope, withhold_notes=withhold_notes))


def advance(state: StudioState, event: EventRow, plans: PlanIndex) -> StudioState:
    """Fold one event and render nothing: for a caller that keeps a snapshot per scope and takes `diff` itself (the
    service). The same state object when the event was already folded (P2)."""
    return _fold(state, event, plans)


def fold(state: StudioState, event: EventRow, plans: PlanIndex, *, scope: StudioScope = EVERY_RUN,
         withhold_notes: frozenset[str] = frozenset()) -> tuple[StudioState, tuple[StudioDelta, ...]]:
    """Fold one event: the new state and the deltas from `snapshot(state, state.at)` to `snapshot(new, new.at)` in `scope`."""
    new = _fold(state, event, plans)
    return (state, ()) if new is state else (new, _step_deltas(state, new, scope, withhold_notes))


def tick(state: StudioState, at: datetime, *, scope: StudioScope = EVERY_RUN,
         withhold_notes: frozenset[str] = frozenset()) -> tuple[StudioState, tuple[StudioDelta, ...]]:
    """Move the instant to `at` with no event (never backwards): the deltas of the windows that ended."""
    if state.at is not None and at <= state.at:
        return state, ()
    new = replace(state, at=at)
    return new, _step_deltas(state, new, scope, withhold_notes)


def drop_run(state: StudioState, run_id: str, *, scope: StudioScope = EVERY_RUN,
             withhold_notes: frozenset[str] = frozenset()) -> tuple[StudioState, tuple[StudioDelta, ...]]:
    """Forget a run (the service: 10 minutes after it ends); its counters go with it."""
    if run_id not in state.runs:
        return state, ()
    new = StudioState({key: run for key, run in state.runs.items() if key != run_id}, state.at)
    return new, _step_deltas(state, new, scope, withhold_notes)


def blank_notes(state: StudioState, run_ids: Iterable[str]) -> StudioState:
    """The state with the notes kept for these runs dropped (the service's `withhold` and `release`, so a note shows only
    when it was written after the last of them). The same state object when none of them keeps a note."""
    noted = [key for key in set(run_ids) & state.runs.keys()
             if any(act.note is not None for act in state.runs[key].acts.values())]
    if not noted:
        return state
    runs = dict(state.runs)
    for key in noted:                                               # a new run and new activities: the given state is not changed
        runs[key] = replace(runs[key], acts={name: replace(act, note=None) for name, act in runs[key].acts.items()})
    return StudioState(runs, state.at)


def project(events: Iterable[EventRow], plans: PlanIndex, at: datetime, scope: StudioScope, *,
            withhold_notes: frozenset[str] = frozenset()) -> StudioSnapshot:
    """The snapshot at `at` of `events` folded in `(run_id, seq)` order (P3); its cursor is "" (M7-D21)."""
    state = EMPTY
    for event in sorted(events, key=lambda e: (e.run_id, e.seq)):
        state = _fold(state, event, plans)
    return snapshot(state, at, scope, withhold_notes=withhold_notes)


# --- snapshot ----------------------------------------------------------------------------------------------------------------


def tag(n: int) -> str:
    """The nth run's tag letter: A to Z, then AA, AB and on."""
    letters = ""
    while True:
        letters = chr(ord("A") + n % 26) + letters
        n = n // 26 - 1
        if n < 0:
            return letters


def _review_targets(run: _Run, act: _Act) -> tuple[str, ...]:
    places = [_where(run.acts.get(producer)) for producer, _ in act.feeds]
    return tuple(dict.fromkeys(place for place in places if place is not None and place != act.agent))


def _presence_of(run: _Run, act: _Act) -> tuple[str, datetime, str | None, tuple[str, ...]]:
    """(state, since, reason, targets) of a live activity (AGENT_STUDIO section 4)."""
    if act.kind in ("gate", "question"):
        return "waiting_owner", act.since, act.reason, ("owner",)
    if act.status == "blocked":
        return "blocked", act.since, act.reason, ()
    if run.pause is not None:
        return "paused", run.pause[1], run.pause[0], ()
    if act.status == "queued":
        return "queued", act.since, act.reason, ()
    if act.status == "pending":
        waited = [_where(run.acts.get(dep)) for dep in act.deps
                  if dep in run.acts and run.acts[dep].status not in ("done", "skipped")]
        return "waiting", act.since, None, tuple(dict.fromkeys(w for w in waited if w is not None and w != act.agent))
    if act.agent == "critic" and act.kind != "phase":
        return "reviewing", act.since, None, _review_targets(run, act)
    state = "working" if act.tools or act.kind in ("tool", "map", "reduce") else "thinking"
    return state, act.since, None, (act.route,) if act.route else ()


def _activities(run: _Run, run_tag: str, at: datetime, notes: bool) -> list[tuple[str, Activity]]:
    out: list[tuple[str, Activity]] = []
    for key in sorted(run.acts) if run.ended_at is None else ():
        act = run.acts[key]
        if act.agent is None or act.status in ("done", "skipped"):
            continue
        state, since, reason, targets = _presence_of(run, act)
        eta = act.eta or (None, None)
        out.append((act.agent, Activity(
            run_id=run.run_id, run_tag=run_tag, step_id=act.step_id, title=act.title, state=state, since=since, desk=act.desk,
            tool=act.tools[max(act.tools)][0] if act.tools else None, model=act.model, note=act.note if notes else None,
            attempt=act.attempt, reason=reason, gate_id=act.gate_id, targets=targets, eta_p50_s=eta[0], eta_p80_s=eta[1])))
    for timed in run.timed:
        if timed.start <= at < timed.start + timedelta(milliseconds=timed.ms):                 # P5
            out.append((timed.agent, Activity(
                run_id=run.run_id, run_tag=run_tag, step_id=timed.step_id, title=timed.title, state=timed.state,
                since=timed.start, desk=timed.desk, reason=timed.reason, targets=timed.targets)))
    return out


def _station(station: str, label: str, *states: tuple[bool, str], detail: dict[str, Any] | None = None) -> StationState:
    state = next((name for on, name in states if on), "idle")
    suffix = " · degraded" if state == "degraded" else ""
    return StationState(station=station, state=state, label=label + suffix, detail=detail or {})


def _board_state(act: _Act) -> str:
    return {"queued": "pending", "blocked": "failed"}.get(act.status, act.status)


def _stations(runs: list[_Run], tags: Mapping[str, str]) -> tuple[StationState, ...]:
    live = [run for run in runs if run.ended_at is None]
    acts = [act for run in live for act in run.acts.values()]
    tools = [call for act in acts for call in act.tools.values()]
    busy = {_station_of_tool(tool) for tool, _ in tools} | {a.station for a in acts if a.agent is None and a.status == "running"}
    degraded = {_SERVICE_STATION.get(service) for run in live for service in run.degraded}
    steps = [act for run in runs for act in run.acts.values() if act.kind not in _NOT_STEPS]
    board = tuple({"tag": tags[run.run_id], "locked": run.locked,
                   "steps": tuple({"id": act.key, "state": _board_state(act)} for act in run.acts.values()
                                  if act.kind not in _NOT_STEPS)} for run in runs)
    kernels = tuple({"id": kernel, "state": state} | ({"egress_host": run.egress[kernel]} if kernel in run.egress else {})
                    for run in live for kernel, state in sorted(run.kernels.items()))
    used, caps = sum(run.usd for run in runs), [run.cap_usd for run in runs if run.cap_usd is not None]
    budget = next((level for level in ("exhausted", "warning_80") if any(run.budget == level for run in live)), None)
    ledger = {"used": used, "cap": sum(caps) if caps else None} | ({"budget": budget} if budget else {})
    gates = sum(act.kind == "gate" for act in acts)
    questions = sum(act.kind == "question" for act in acts)
    timed_run = next((run for run in live if run.eta is not None), None)
    eta = timed_run.eta if timed_run else (None, None)
    stage = next((run.argus_stage for run in live if run.argus_stage), None)
    evidence = sum(run.evidence for run in runs)
    return (
        _station("door", "Door"),
        _station("dag_board", f"{sum(a.status == 'done' for a in steps)}/{len(steps)} steps",
                 (any(a.status == "running" for run in live for a in run.acts.values() if a.kind not in _NOT_STEPS), "busy"),
                 detail={"runs": board}),
        _station("vault", "Noetrix", ("vault" in degraded, "degraded"), ("vault" in busy, "busy"),
                 detail={"evidence": evidence} if evidence else None),
        _station("window", f"ARGUS · {stage}" if stage else "ARGUS", ("window" in degraded, "degraded"),
                 ("window" in busy, "busy")),
        _station("kernels", f"Kernels {len(kernels)}", ("kernels" in degraded, "degraded"),
                 (any(k["state"] in ("oom", "timeout") for k in kernels), "attention"), ("kernels" in busy, "busy"),
                 detail={"kernels": kernels}),
        _station("ledger", f"${used:.2f} / ${sum(caps):.2f}" if caps else f"${used:.2f}",
                 (budget == "exhausted", "down"), (budget == "warning_80", "attention"), detail=ledger),
        _station("clock", f"{tags[timed_run.run_id]} ~{math.ceil(eta[0] / 60)} min" if timed_run else "Clock",
                 detail={"p50_s": eta[0], "p80_s": eta[1], "owner_wait": gates + questions > 0}),
        _station("outbox", "Outbox", (any(l3 for _, l3 in tools), "attention")),
        _station("owner", f"{gates + questions} waiting" if gates + questions else "You", (gates + questions > 0, "attention"),
                 detail={"gates": gates, "questions": questions}),
    )


def snapshot(state: StudioState, at: datetime, scope: StudioScope, *,
             withhold_notes: frozenset[str] = frozenset()) -> StudioSnapshot:
    """The room at `at` for the runs in `scope` (both fields None: every run folded). The cursor is left ""."""
    runs = sorted((run for run in state.runs.values() if run.created and scope.run_id in (None, run.run_id)
                   and scope.project in (None, run.project)), key=lambda run: (run.first_ts, run.run_id))
    tags = {run.run_id: tag(n) for n, run in enumerate(runs)}
    order = {run.run_id: n for n, run in enumerate(runs)}
    activities: dict[str, list[Activity]] = {agent: [] for agent in AGENTS}
    flags: dict[str, list[Flag]] = {agent: [] for agent in AGENTS}
    tokens: dict[str, list[tuple[datetime, int, int, ArtifactChip]]] = {agent: [] for agent in AGENTS}
    idle: dict[str, list[datetime]] = {agent: [] for agent in AGENTS}
    for run in runs:
        run_tag = run.title if scope.run_id is not None else tags[run.run_id]      # the title in single-run scope
        notes = run.policy in _NOTES_OK and run.run_id not in withhold_notes
        for agent, activity in _activities(run, run_tag, at, notes):
            activities[agent].append(activity)
        for agent, mark in run.idle_marks.items():
            idle[agent].append(mark)
        for timed in run.timed:
            idle[timed.agent].append(timed.start + timedelta(milliseconds=timed.ms))
        for alias, (agent, kind, ts, seq) in run.desk.items():
            tokens[agent].append((ts, order[run.run_id], seq, ArtifactChip(alias=alias, kind=kind, run_tag=run_tag)))
        if run.ended_at is not None:
            continue
        for agent, flag in run.flags:
            flags[agent].append(flag)
        for act in run.acts.values():                               # service.degraded for the provider of its activity
            if act.agent is not None and act.status == "running" and act.provider in run.degraded \
                    and act.provider not in _SERVICE_STATION:
                flags[act.agent].append(Flag(kind="provider_degraded", label=act.provider, run_id=run.run_id,
                                             step_id=act.step_id, since=run.degraded[act.provider]))
    agents = []
    for agent in AGENTS:
        mine = sorted(activities[agent], key=lambda a: (RANK[a.state], a.since, order[a.run_id], a.step_id or "", a.title,
                                                         a.gate_id or ""))
        since = mine[0].since if mine else max((mark for mark in idle[agent] if mark <= at), default=NEVER)
        agents.append(AgentPresence(
            agent=agent, state=mine[0].state if mine else "idle", since=since, activities=tuple(mine),
            flags=tuple(sorted(flags[agent], key=lambda f: (f.since, f.kind, f.label, f.run_id or "", f.step_id or ""))),
            desk=tuple(chip for *_, chip in sorted(tokens[agent], key=lambda t: t[:3])[-MAX_DESK:])))
    transients = sorted((t for run in runs for t in run.transients if t.at <= at < t.at + timedelta(milliseconds=t.duration_ms)),
                        key=lambda t: (t.at, t.id))
    chips = tuple(RunChip(run_id=run.run_id, tag=tags[run.run_id], title=run.title, status=run.status, tier=run.tier,
                          eta_p50_s=run.eta[0] if run.eta else None, eta_p80_s=run.eta[1] if run.eta else None, usd=run.usd,
                          cap_usd=run.cap_usd) for run in runs)
    banners = tuple(dict.fromkeys(name for run in runs for name in run.banners))
    return StudioSnapshot(at=at, scope=scope, agents=tuple(agents), stations=_stations(runs, tags), transients=tuple(transients),
                          runs=chips, banners=banners)


# --- deltas ------------------------------------------------------------------------------------------------------------------


def diff(before: StudioSnapshot, after: StudioSnapshot) -> tuple[StudioDelta, ...]:
    """The deltas that turn `before` into `after` (one scope; `after.at` not earlier), each at `after.at` with cursor ""."""
    def delta(kind: str, **value: Any) -> StudioDelta:
        return StudioDelta(cursor="", at=after.at, kind=kind, **value)

    was_agents, was_stations = {a.agent: a for a in before.agents}, {s.station: s for s in before.stations}
    was_runs, was_transients = {r.run_id: r for r in before.runs}, {t.id for t in before.transients}
    now_runs = {r.run_id for r in after.runs}
    out = [delta("run_removed", run_id=run_id) for run_id in was_runs if run_id not in now_runs]
    out += [delta("run", run=chip) for chip in after.runs if was_runs.get(chip.run_id) != chip]
    out += [delta("presence", presence=a) for a in after.agents if was_agents.get(a.agent) != a]
    out += [delta("station", station=s) for s in after.stations if was_stations.get(s.station) != s]
    out += [delta("transient", transient=t) for t in after.transients if t.id not in was_transients]
    if before.banners != after.banners:
        out.append(delta("banner", banners=after.banners))
    return tuple(out)


def apply_delta(snapshot: StudioSnapshot, delta: StudioDelta) -> StudioSnapshot:
    """M7.md section 9.1: the snapshot at `delta.at` with `delta.cursor`; transients with `t + duration <= delta.at` dropped.

    A presence or a station replaces its own; a transient is added; a run is added or replaced, the chips kept in tag order;
    `run_removed` takes the run's chip and its transients; a banner delta is the whole list."""
    agents, stations, transients = snapshot.agents, snapshot.stations, snapshot.transients
    runs, banners = snapshot.runs, snapshot.banners
    if delta.presence is not None:
        agents = tuple(delta.presence if a.agent == delta.presence.agent else a for a in agents)
    elif delta.station is not None:
        stations = tuple(delta.station if s.station == delta.station.station else s for s in stations)
    elif delta.transient is not None:
        transients = (*(t for t in transients if t.id != delta.transient.id), delta.transient)
    elif delta.run is not None:
        runs = tuple(sorted((*(r for r in runs if r.run_id != delta.run.run_id), delta.run), key=lambda r: (len(r.tag), r.tag)))
    elif delta.run_id is not None:
        runs = tuple(r for r in runs if r.run_id != delta.run_id)
        transients = tuple(t for t in transients if t.run_id != delta.run_id)
    elif delta.banners is not None:
        banners = delta.banners
    live = sorted((t for t in transients if t.at + timedelta(milliseconds=t.duration_ms) > delta.at), key=lambda t: (t.at, t.id))
    return snapshot.model_copy(update={"at": delta.at, "cursor": delta.cursor, "agents": agents, "stations": stations,
                                       "transients": tuple(live), "runs": runs, "banners": banners})
