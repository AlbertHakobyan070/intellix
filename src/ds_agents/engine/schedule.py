"""`schedule()`: the pure scheduler of the run engine (docs/contracts/M3a.md section 6.3; M3a-D25 to D31, D33, D35, D36, D41,
D42 and D44).

Contract:
- `schedule(plan, state, capacity)` returns what the run does next, grouped and sorted as section 6.3's output order says. It
  reads each plan step's state from the state table (live, rejected, done, gated, skipped, failed, pending), then evaluates the
  numbered items in order - draining, gate expiry, old live attempts, resume, the per-step rules, start, the report gate and
  terminal - without mutating anything. One call reads one state: an action it emits affects other steps on the next call.
- A pre-registration that differs from the locked one derives a scheduler `deviation` gate (M5a 10.3): absent opens it, open
  waits (the lock step's turn ends; without `$steps` no new attempt starts), approved by the owner goes on, anything else
  (rejected, cancelled, expired, an automatic approval) fails `lock_deviation`. Its slot is the run's and the full diff's, not
  the revision's, so an approved deviation is not asked again after a replan (M5a Revision 10).
  The report gate reads critic.grounding's verdict fact and its timeout follows the plan's `report_auto_window_s` (M5a 10.4).
- A run failure (missing_output, an on_exhausted abort, the owner's abort, lock_failed, lock_deviation) makes the call's whole
  output CancelAttempt(run_failed) for every live attempt plus one FailRun for the first failure in plan order; only draining
  comes before it.
- `base` is the parent of a "preregistration locked" revision and the revision itself otherwise, so a lock revision continues
  its parent's attempts, questions and report slot (M3a-D41). Scheduler gates are keyed by step key, so a decision carries over
  to a new revision exactly when the key does (M3a-D27).
- The dependencies of a step are its `depends_on` and the steps its inputs read from (the compiler makes the second a subset of
  the first). A map or reduce step runs as one attempt (M3a-D33). Capacity counts only running attempts of non-gate steps
  (M3a-D31), and only a non-gate candidate taken holds back the budget left-outs; the budget fit checks only the kinds a
  candidate spends, summed in Decimal (M3a-D44). A skipped step stays skipped when a dependency is later rejected (M3a-D45).
  A budget left-out's `ask_owner` prompt names the latest failed attempt's failure ("failed (<f>), and a retry needs more
  <kinds>"), else "cannot start: it needs more <kinds>", the short kinds in words in BUDGET_KINDS order; its `AskOwner.failure`
  and slot stay "budget" (M5b Revision 15 ruling 3). Every `AskOwner` names the step's `title` and, for a budget left-out, the
  kinds it is `short_of` (M7 Revision 14 §32.2).
  A start is a retry when the newest attempt of the current or base revision that was not drained failed (M3a-D29).
- `state.gates` holds every gate of the run; only the ids this call derives are read, the rest are ignored (M3a-D48).
- ValueError when the state is of another run or revision, when a gate this call derives was decided otherwise than approve
  or reject (edited, or expired with choose; M3a-D36), when the dependencies form a cycle, when a lock revision has no parent,
  and when a `run.<n>` input names no plan input (V003): the last three cannot happen in a validated plan.

Pure: no I/O, no clock, no randomness, no environment reads, no LLM; no output order depends on set or dict iteration."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from itertools import combinations
from typing import Any, NamedTuple

from pydantic import ValidationError

from ds_agents.checks.models import GroundingVerdict
from ds_agents.plan.canonical import digest, step_key, substrate_ref
from ds_agents.plan.conditions import evaluate, paths
from ds_agents.plan.ir import DEFAULT_CAPACITY, Capacity, GateState, InputBinding, Json, PlanRevision, Preregistration, Step

from .actions import (
    Action,
    AskOwner,
    CancelAttempt,
    CompleteRun,
    ExpireGate,
    FailRun,
    LockPreregistration,
    MarkDegraded,
    MarkSkipped,
    MarkSucceeded,
    OpenGate,
    ReadyStep,
    ReplanFailure,
    RequestReplan,
    StartStep,
)
from .state import (
    BUDGET_KINDS,
    LIVE,
    LOCK_REASON,
    Attempt,
    Failure,
    RunState,
    _named,
    _steps_refs,
    gate_id,
    lock_revision,
    prereg_diff,
    question_id,
    report_prompt,
    skip_key,
    step_image,
)

# the output groups of section 6.3, in order
_EXPIRE, _CANCEL, _SKIP, _SUCCEED, _DEGRADE, _ASK, _REPLAN, _OPEN, _LOCK, _RESUME, _START, _READY, _END = range(13)
_KIND_WORDS = {"llm_usd": "model spend", "tool_calls": "tool calls", "sandbox_seconds": "sandbox CPU time"}   # M5b Rev 15 r3


def schedule(plan: PlanRevision, state: RunState, capacity: Capacity = DEFAULT_CAPACITY) -> tuple[Action, ...]:
    if state.run_id != plan.run_id or state.revision != plan.revision:
        raise ValueError(f"the state is of {state.run_id} revision {state.revision}, the plan of {plan.run_id} revision "
                         f"{plan.revision}")
    return _Call(plan, state, capacity).run()


class _Key(NamedTuple):
    key: str                                   # key(S)
    inputs: tuple[tuple[str, str], ...]        # what it covers, sorted by input name


class _Missing(NamedTuple):
    source: str                                # "<D>.<o>": a done source without a non-optional output


def _source_step(binding: InputBinding) -> str | None:
    head = binding.source.rpartition(".")[0]
    return None if head == "run" else head


def _dependencies(step: Step) -> tuple[str, ...]:
    return tuple(dict.fromkeys([*step.depends_on, *filter(None, map(_source_step, step.inputs))]))


def _estimate(step: Step) -> dict[str, Decimal]:
    if step.kind == "gate":
        return dict.fromkeys(BUDGET_KINDS, Decimal(0))
    b = step.budget
    return {"llm_usd": Decimal(repr(b.usd)), "tool_calls": Decimal(repr(b.tool_calls)),
            "sandbox_seconds": Decimal(repr(b.sandbox_cpu_s))}


def _nest(facts: list[tuple[str, str, Json]]) -> dict[str, Any]:
    """The facts nested by step-id segments, then output: the `steps` root of a late condition's context."""
    keys = [(*sid.split("."), output) for sid, output, _ in facts]
    for a, b in combinations(keys, 2):
        if a[:len(b)] == b[:len(a)]:
            raise ValueError(f"the facts {'.'.join(a)} and {'.'.join(b)} nest into one path: no step id may be a dot-prefix of "
                             "another (V002)")
    root: dict[str, Any] = {}
    for sid, output, value in facts:
        node = root
        for segment in sid.split("."):
            node = node.setdefault(segment, {})
        node[output] = value
    return root


class _Call:
    """One evaluation of section 6.3 over one (plan, state, capacity). Step states and keys are memoized per call."""

    def __init__(self, plan: PlanRevision, state: RunState, capacity: Capacity) -> None:
        self.plan, self.state, self.capacity = plan, state, capacity
        self.run_id, self.r = plan.run_id, plan.revision
        if plan.reason == LOCK_REASON and plan.parent_revision is None:
            raise ValueError("a 'preregistration locked' revision continues its parent, but its parent_revision is None")
        self.base = plan.parent_revision if plan.reason == LOCK_REASON else plan.revision
        self.steps = {s.id: s for s in plan.steps}
        self.ids = [s.id for s in plan.steps]
        self.pos = {sid: i for i, sid in enumerate(self.ids)}
        self.deps = {s.id: _dependencies(s) for s in plan.steps}
        self.attempts = {s.step_id: s.attempts for s in state.steps}
        self.gates = {g.gate_id: g for g in state.gates}
        self.questions = {q.question_id: q for q in state.questions}
        self.memo = {m.step_key: m for m in state.memo}
        self.facts = {(f.step_id, f.output): f.value for f in state.facts}
        self.attached = set(state.attached)
        self.run_inputs = {i.name: i.sha256 for i in plan.inputs}
        for s in plan.steps:
            for b in s.inputs:
                head, _, name = b.source.rpartition(".")
                if head == "run" and name not in self.run_inputs:
                    raise ValueError(f"step {s.id} binds {b.source}, which names no plan input (V003)")
        self.prereg_refs = _steps_refs(plan.preregistration)
        self.status_of: dict[str, str] = {}
        self.key_of: dict[str, _Key | _Missing | None] = {}
        self.visiting: set[str] = set()
        self.out: list[tuple[tuple, int, Action]] = []
        self.failures: list[tuple[int, int, str, str]] = []      # (plan order, found order, reason, step)
        self.replans: list[ReplanFailure] = []
        self.candidates: list[str] = []
        self.locks: list[str] = []
        self.cancelled: set[tuple[str, int]] = set()
        self.waiting = state.replan_pending                      # terminal's "waiting"
        self.requests_replan = False
        self.deviating = False                                   # a no-$steps deviation gate is open: no new attempt starts

    # --- the call --------------------------------------------------------------------------------------------------------

    def run(self) -> tuple[Action, ...]:
        if self.state.draining:
            return self.drain()
        deviation = self.deviation()
        if deviation is not None:
            return self.fail_output(*deviation)
        self.old_attempts()
        self.resume()
        for sid in self.ids:
            self.per_step(sid)
        left = self.start()
        self.requests_replan = bool(self.replans) and not self.state.replan_pending
        if self.requests_replan:
            failures = tuple(sorted(self.replans, key=lambda f: (self.pos[f.step_id], f.attempt)))
            self.emit(_REPLAN, RequestReplan(revision=self.r, failures=failures))
        for sid in self.locks:                                   # after item 6: a replan it requests holds the lock
            self.lock(sid)
        self.report()
        if self.failures:
            _, _, reason, sid = min(self.failures)
            return self.fail_output(reason, sid)
        self.terminal(left)
        return self.output()

    def emit(self, group: int, action: Action, step: str | None = None) -> None:
        """Queue `action` under section 6.3's order: (group, plan order, step id, attempt, gate_id); steps absent from the plan
        after plan steps, by id; an action with no step after every step action of its group, by gate_id."""
        if step is None and group != _END:
            step = getattr(action, "step_id", None)
        gid = getattr(action, "gate_id", "")
        if step is None:
            order: tuple = (group, 1, 0, "", 0, gid)
        else:
            order = (group, 0, self.pos.get(step, len(self.pos)), step, getattr(action, "attempt", None) or 0, gid)
        self.out.append((order, len(self.out), action))

    def output(self) -> tuple[Action, ...]:
        return tuple(action for _, _, action in sorted(self.out, key=lambda entry: entry[:2]))

    def fail(self, sid: str, reason: str) -> None:
        self.failures.append((self.pos[sid], len(self.failures), reason, sid))

    def fail_output(self, reason: str, sid: str | None) -> tuple[Action, ...]:
        self.out = []
        for step_state in self.state.steps:
            for a in step_state.attempts:
                if a.status in LIVE:
                    self.emit(_CANCEL, CancelAttempt(step_id=step_state.step_id, revision=a.revision, attempt=a.attempt,
                                                     reason="run_failed"))
        self.emit(_END, FailRun(revision=self.r, reason=reason, step_id=sid))
        return self.output()

    # --- attempts, gates and questions -----------------------------------------------------------------------------------

    def cur(self, sid: str) -> list[Attempt]:
        return [a for a in self.attempts.get(sid, ()) if a.revision in (self.r, self.base)]

    def latest(self, sid: str) -> Attempt | None:
        cur = self.cur(sid)
        return cur[-1] if cur else None

    def old(self, sid: str) -> Attempt | None:
        return next((a for a in self.attempts.get(sid, ())
                     if a.revision < self.r and a.revision != self.base and a.status in LIVE), None)

    def next_attempt(self, sid: str) -> int:
        every = self.attempts.get(sid)
        return every[-1].attempt + 1 if every else 1

    def is_attached(self, sid: str, a: Attempt) -> bool:
        return substrate_ref(self.run_id, a.revision, sid, a.attempt) in self.attached

    def gate(self, slot: str) -> tuple[str, GateState | None, str]:
        """(gate id, gate, verdict): absent, open, approved (approved, or expired with approve) or rejected (rejected,
        cancelled, or expired with reject)."""
        gid = gate_id(self.run_id, slot)
        g = self.gates.get(gid)
        if g is None:
            return gid, None, "absent"
        if g.status in ("open", "approved"):
            return gid, g, g.status
        if g.status in ("rejected", "cancelled"):
            return gid, g, "rejected"
        if g.status == "expired" and g.decision.action in ("approve", "reject"):
            return gid, g, "approved" if g.decision.action == "approve" else "rejected"
        raise ValueError(f"scheduler gate {gid} is {g.status} with {g.decision.action!r}: scheduler gates take approve or reject "
                         "only (M3a-D36)")

    def hold(self, g: GateState, default: str) -> None:
        """An open scheduler gate this call derives: the run waits on it, and once its deadline has passed it expires with its
        default (item 2) while the rest of the call still treats it as open."""
        self.waiting = True
        if g.deadline_at is not None and g.deadline_at <= self.state.now:
            self.emit(_EXPIRE, ExpireGate(gate_id=g.gate_id, action=default), step=g.step_id)

    def answer(self, slot: str) -> str | None:
        """The option of the answered or defaulted question of `slot`, else None."""
        q = self.questions.get(question_id(self.run_id, slot))
        return q.option if q is not None and q.status in ("answered", "defaulted") else None

    # --- the state table, dependencies and keys --------------------------------------------------------------------------

    def status(self, sid: str) -> str:
        if sid not in self.status_of:
            if sid in self.visiting:
                raise ValueError(f"the plan's dependencies form a cycle through {sid}")
            self.visiting.add(sid)
            self.status_of[sid] = self._status(sid)
            self.visiting.discard(sid)
        return self.status_of[sid]

    def _status(self, sid: str) -> str:
        step, cur = self.steps[sid], self.cur(sid)
        last = cur[-1] if cur else None
        if (last is not None and last.status in LIVE) or self.old(sid) is not None:
            return "live"
        if self.rejected(sid, step, cur, last):
            return "rejected"
        if last is not None and last.status in ("succeeded", "degraded"):
            if step.gate is None or step.gate.when != "after":
                return "done"
            return "done" if self.gate(f"{sid}:{last.step_key}:after:{step.gate.kind}")[2] == "approved" else "gated"
        if last is not None and last.status == "skipped":
            return "skipped"
        if last is not None and last.status == "failed" and not self.retryable(sid, step, cur, last):
            return "failed"
        return "pending"

    def rejected(self, sid: str, step: Step, cur: list[Attempt], last: Attempt | None) -> bool:
        gate = step.gate
        if gate is not None and gate.when == "before":
            key = self.key(sid)
            if isinstance(key, _Key) and self.gate(f"{sid}:{key.key}:before:{gate.kind}")[2] == "rejected":
                return True
        if gate is not None and gate.when == "after" and last is not None:
            if self.gate(f"{sid}:{last.step_key}:after:{gate.kind}")[2] == "rejected":
                return True
        if last is not None and last.status == "cancelled" and last.failure == "rejected":
            return True
        every = self.attempts.get(sid, ())
        if not cur and every and every[-1].status == "cancelled" and every[-1].failure == "rejected":
            key = self.key(sid)                                  # a kept older attempt: rejected while the key is unchanged
            if isinstance(key, _Key) and key.key == every[-1].step_key:
                return True
        if last is not None and last.status == "skipped":
            return False                                         # a skipped step stays skipped (M3a-D45)
        return any(d in self.steps and self.status(d) == "rejected" for d in self.deps[sid])

    def retryable(self, sid: str, step: Step, cur: list[Attempt], last: Attempt) -> bool:
        policy = step.retry
        failed = sum(a.status == "failed" for a in cur)          # cancelled attempts never count
        if last.failure in policy.on and last.failure not in ("budget", "error") and failed < policy.max_attempts:
            return True
        return self.answer(f"{self.base}:{sid}:{last.attempt}:ask_owner") == "retry"

    def reads(self, sid: str, dep: str) -> list[InputBinding]:
        return [b for b in self.steps[sid].inputs if _source_step(b) == dep]

    def satisfied(self, sid: str, dep: str) -> bool:
        if dep not in self.steps:
            return False
        status = self.status(dep)
        return status == "done" or (status == "skipped" and not self.steps[dep].requires_lock
                                    and all(b.optional for b in self.reads(sid, dep)))

    def ancestors(self, sid: str) -> set[str]:
        seen: set[str] = set()
        stack = [sid]
        while stack:
            for d in self.deps[stack.pop()]:
                if d in self.steps and d not in seen:
                    seen.add(d)
                    stack.append(d)
        return seen

    def skippers(self, sid: str) -> list[str]:
        """The skipped steps that skip `sid`, in plan order: a dependency feeding a non-optional input, and a requires_lock step
        it depends on directly or transitively."""
        found = {d for d in self.deps[sid] if d in self.steps and self.status(d) == "skipped"
                 and any(not b.optional for b in self.reads(sid, d))}
        found |= {a for a in self.ancestors(sid) if self.steps[a].requires_lock and self.status(a) == "skipped"}
        return sorted(found, key=self.pos.__getitem__)

    def key(self, sid: str) -> _Key | _Missing | None:
        """key(S) once it is known, `_Missing` for a done source without a non-optional output, else None."""
        if sid not in self.key_of:
            self.key_of[sid] = self._key(sid)
        return self.key_of[sid]

    def _key(self, sid: str) -> _Key | _Missing | None:
        step = self.steps[sid]
        if not all(self.satisfied(sid, d) for d in self.deps[sid]):
            return None
        if step.confirmatory and self.prereg_refs:
            return None
        inputs: dict[str, str] = {}
        for b in step.inputs:
            source, _, output = b.source.rpartition(".")
            if source == "run":
                sha = self.run_inputs[output]                    # V003, checked in __init__
            elif self.status(source) == "done":
                sha = next((o.sha256 for o in self.latest(source).outputs if o.name == output), None)
            else:
                continue                                         # a skipped source satisfies only optional inputs: left out
            if sha is not None:
                inputs[b.name] = sha
            elif not b.optional:
                return _Missing(b.source)
        key = step_key(plan=self.plan, step_id=sid, inputs=inputs, image=step_image(self.plan, step))
        return _Key(key, tuple(sorted(inputs.items())))

    def has_output(self, sid: str, output: str) -> bool:
        return any(o.name == output for o in self.latest(sid).outputs)

    # --- item 1: draining; the lock deviation at once -------------------------------------------------------------------

    def drain(self) -> tuple[Action, ...]:
        live = False
        for step_state in self.state.steps:
            for a in step_state.attempts:
                if a.status == "waiting_gate":
                    self.emit(_CANCEL, CancelAttempt(step_id=step_state.step_id, revision=a.revision, attempt=a.attempt,
                                                     reason="drained"))
                elif a.status == "running" and not self.is_attached(step_state.step_id, a):
                    self.emit(_RESUME, self.resume_action(step_state.step_id, a))
                live = live or a.status in LIVE
        if not live:
            self.emit(_END, CompleteRun(revision=self.r, status="cancelled", resumable=True, reason="drained"))
        return self.output()

    def deviation(self) -> tuple[str, str | None] | None:
        """The no-$steps case (M5a 10.3): a failure once the gate is rejected, else None (an open one holds new starts)."""
        locked, prereg = self.state.locked, self.plan.preregistration
        if locked is None or self.prereg_refs or locked == prereg:
            return None
        lock_step = next((s.id for s in self.plan.steps if s.requires_lock), None)
        verdict = self.deviation_gate(locked, prereg, lock_step)
        if verdict == "rejected":
            return f"lock_deviation:{lock_step or 'plan'}", lock_step
        self.deviating = verdict != "approved"
        return None

    def deviation_gate(self, locked: Preregistration, proposed: Preregistration | None, lock_step: str | None) -> str:
        """The scheduler gate of one distinct deviation: opens it when absent; its verdict otherwise. The slot is keyed on the
        run and the full diff only (M5a Revision 10 (1)), so an approval survives a replan that keeps the same diff; only the
        owner's approval acknowledges it (Revision 10 (2))."""
        full = prereg_diff(locked, proposed, limit=None)
        if not full:
            raise ValueError("the proposed pre-registration differs from the locked one but prereg_diff is empty")
        slot = f"_run:deviation:{digest(full)[:16]}"
        g = self.gates.get(gate_id(self.run_id, slot))
        if g is not None and (g.status == "expired" or g.status == "approved" and not g.decision.decided_by.startswith("owner:")):
            return "rejected"                            # a timeout or an automatic decision never acknowledges a deviation
        gid, g, verdict = self.gate(slot)
        if verdict == "absent":
            prompt = prereg_diff(locked, proposed, withhold=self.plan.data_policy == "local_only")
            self.emit(_OPEN, OpenGate(gate_id=gid, gate_kind="deviation", step_id=lock_step, revision=self.r, attempt=None,
                                      when="run", default_action="reject", timeout_s=None, prompt=prompt), step=lock_step)
            self.waiting = True
        elif verdict == "open":
            self.hold(g, "reject")
        return verdict

    # --- items 3 and 4: old live attempts, resume ------------------------------------------------------------------------

    def old_attempts(self) -> None:
        for step_state in self.state.steps:
            sid = step_state.step_id
            if sid not in self.steps:
                for a in step_state.attempts:
                    if a.status in LIVE:
                        self.supersede(sid, a)
                continue
            old = self.old(sid)
            if old is None:
                continue
            if any(d in self.steps and self.status(d) == "rejected" for d in self.deps[sid]) or self.skippers(sid):
                self.supersede(sid, old)
                continue
            key = self.key(sid)
            if isinstance(key, _Missing):
                self.fail(sid, f"missing_output:{key.source}")
            elif isinstance(key, _Key) and key.key != old.step_key:
                self.supersede(sid, old)

    def supersede(self, sid: str, a: Attempt) -> None:
        self.cancelled.add((sid, a.attempt))
        self.emit(_CANCEL, CancelAttempt(step_id=sid, revision=a.revision, attempt=a.attempt, reason="superseded"))

    def resume(self) -> None:
        for step_state in self.state.steps:
            for a in step_state.attempts:
                if (a.status in LIVE and (step_state.step_id, a.attempt) not in self.cancelled
                        and not self.is_attached(step_state.step_id, a)):
                    self.emit(_RESUME, self.resume_action(step_state.step_id, a))

    @staticmethod
    def resume_action(sid: str, a: Attempt) -> StartStep:
        return StartStep(step_id=sid, revision=a.revision, attempt=a.attempt, resource=a.resource, step_key=a.step_key, inputs=(),
                         image=None, resume=True)

    # --- item 5: the per-step rules --------------------------------------------------------------------------------------

    def per_step(self, sid: str) -> None:
        status = self.status(sid)
        if status == "pending":
            self.pending(sid)
        elif status == "failed":
            last = self.latest(sid)
            self.exhausted(sid, last.failure, last.attempt, budget=False)
        elif status == "gated":
            self.after_gate(sid)

    def pending(self, sid: str) -> None:
        """The late when, the cascade skip, the lock step, the memo, the before-gate and the candidate rule; the first rule that
        acts or waits ends the step's turn."""
        step = self.steps[sid]
        if step.when is not None:
            holds = self.late_when(step)
            if holds is None:
                return
            if not holds:
                self.emit(_SKIP, self.skip(sid, "when_false"))
                return
        skippers = self.skippers(sid)
        if skippers:
            self.emit(_SKIP, self.skip(sid, f"upstream_skipped:{skippers[0]}"))
            return
        if step.requires_lock and self.plan.reason != LOCK_REASON and self.prereg_refs:
            self.locks.append(sid)
            return
        if self.deviating:
            return
        key = self.key(sid)
        if key is None:
            return
        if isinstance(key, _Missing):
            self.fail(sid, f"missing_output:{key.source}")
            return
        hit = self.memo.get(key.key)
        if hit is not None:
            self.emit(_SUCCEED, MarkSucceeded(step_id=sid, revision=self.r, attempt=self.next_attempt(sid),
                                              resource=step.resource, step_key=key.key, source_ref=hit.source_ref,
                                              outputs=hit.outputs))
            return
        gate = step.gate
        if gate is not None and gate.when == "before":
            gid, g, verdict = self.gate(f"{sid}:{key.key}:before:{gate.kind}")
            if verdict == "absent":
                self.emit(_OPEN, OpenGate(gate_id=gid, gate_kind=gate.kind, step_id=sid, revision=self.r, attempt=None,
                                          when="before", default_action=gate.default, timeout_s=gate.timeout_s,
                                          prompt=gate.prompt))
                return
            if verdict == "open":
                self.hold(g, gate.default)
                return
        self.candidates.append(sid)

    def late_when(self, step: Step) -> bool | None:
        """None while a step its steps. paths name is neither done nor skipped, or on a fact hold; else the condition's value."""
        named = list(dict.fromkeys(pair for p in paths(step.when) if p.startswith("steps.")
                                   for pair in _named(self.ids, p.removeprefix("steps."))))
        if any(self.status(d) not in ("done", "skipped") for d, _ in named):
            return None
        present = [(d, o) for d, o in named if self.status(d) == "done" and self.has_output(d, o)]
        if any(pair not in self.facts for pair in present):
            self.waiting = True                                  # a fact hold
            return None
        context = {"params": self.plan.params.get(step.origin.cookbook, {}) if step.origin else {},
                   "steps": _nest([(d, o, self.facts[(d, o)]) for d, o in present]),
                   "inputs": {i.name: {"kind": i.kind, "sha256": i.sha256} for i in self.plan.inputs}}
        return evaluate(step.when, context)

    def skip(self, sid: str, reason: str) -> MarkSkipped:
        return MarkSkipped(step_id=sid, revision=self.r, attempt=self.next_attempt(sid), resource=self.steps[sid].resource,
                           step_key=skip_key(self.run_id, self.r, sid), reason=reason)

    def after_gate(self, sid: str) -> None:
        gate, last = self.steps[sid].gate, self.latest(sid)
        gid, g, verdict = self.gate(f"{sid}:{last.step_key}:after:{gate.kind}")
        if verdict == "absent":
            self.emit(_OPEN, OpenGate(gate_id=gid, gate_kind=gate.kind, step_id=sid, revision=self.r, attempt=last.attempt,
                                      when="after", default_action=gate.default, timeout_s=gate.timeout_s, prompt=gate.prompt))
        elif verdict == "open":
            self.hold(g, gate.default)

    def exhausted(self, sid: str, failure: Failure, attempt: int, *, budget: bool, kinds: tuple[str, ...] = ()) -> None:
        """The terminal-failure rule, for a failed step or a budget left-out (failure "budget", attempt next(S), `kinds` the
        budget kinds it is short of)."""
        step = self.steps[sid]
        how = step.on_exhausted
        if how == "replan":
            self.replans.append(ReplanFailure(step_id=sid, attempt=attempt, failure=failure))
        elif how == "skip":
            self.emit(_SKIP, self.skip(sid, f"exhausted:{failure}"))
        elif how.startswith("degrade:"):
            key = self.key(sid).key if budget else self.latest(sid).step_key
            self.emit(_DEGRADE, MarkDegraded(step_id=sid, revision=self.r, attempt=self.next_attempt(sid), resource=step.resource,
                                             step_key=key, failed_attempt=None if budget else attempt,
                                             degradation=how.removeprefix("degrade:")))
        elif how == "ask_owner":
            slot = f"{self.base}:{sid}:{attempt}:budget:ask_owner" if budget else f"{self.base}:{sid}:{attempt}:ask_owner"
            qid = question_id(self.run_id, slot)
            q = self.questions.get(qid)
            if q is None:
                self.emit(_ASK, AskOwner(question_id=qid, step_id=sid, revision=self.r, attempt=attempt, failure=failure,
                                         prompt=self.budget_prompt(sid, kinds) if budget
                                         else f"Step {sid} failed ({failure}). Retry, skip or abort?",
                                         step_title=step.title, short_of=kinds))
            elif q.status == "open":
                self.waiting = True
            elif q.option == "skip":
                self.emit(_SKIP, self.skip(sid, "owner:skip"))
            elif q.option == "abort":
                self.fail(sid, f"owner_abort:{sid}")
            # "retry" made the step retryable, or the candidate exempt, so it never reaches here; a cancelled question decides
            # nothing and waits on nothing
        else:                                                    # "abort": the ON_EXHAUSTED pattern allows nothing else
            self.fail(sid, f"abort:{sid}:{failure}")

    def budget_prompt(self, sid: str, kinds: tuple[str, ...]) -> str:
        """M5b Revision 15 ruling 3: a budget left-out names the latest attempt's failure, if it failed, and the short kinds."""
        need = " and ".join(_KIND_WORDS[k] for k in kinds)
        last = self.latest(sid)
        if last is not None and last.status == "failed":
            return (f"Step {sid} failed ({last.failure}), and a retry needs more {need} than the run has left. "
                    "Retry, skip or abort?")
        return f"Step {sid} cannot start: it needs more {need} than the run has left. Retry, skip or abort?"

    def lock(self, sid: str) -> None:
        """The lock-step rule: wait for a pending or requested replan, the dependencies, the named producers and their facts; then
        lock, or fail lock_failed or lock_deviation."""
        if self.state.replan_pending or self.requests_replan:
            return
        if not all(self.satisfied(sid, d) for d in self.deps[sid]):
            return
        named = [pair for ref in self.prereg_refs for pair in _named(self.ids, ref.removeprefix("$steps."))]
        if any(self.status(d) not in ("done", "skipped") for d, _ in named):
            return
        present = {(d, o) for d, o in named if self.status(d) == "done" and self.has_output(d, o)}
        if any(pair not in self.facts for pair in present):
            self.waiting = True                                  # a fact hold
            return
        try:                                                     # a skipped producer's stale fact is never locked
            locked = lock_revision(self.plan, [f for f in self.state.facts if (f.step_id, f.output) in present],
                                   revision=self.r + 1)
        except KeyError as error:
            self.fail(sid, f"lock_failed:{sid}:{error.args[0]}")
            return
        except ValidationError as error:
            self.fail(sid, f"lock_failed:{sid}:" + ".".join(str(part) for part in error.errors()[0]["loc"]))
            return
        if self.state.locked is None or self.state.locked == locked.preregistration:
            self.emit(_LOCK, LockPreregistration(revision=self.r, step_id=sid))
        else:                                                    # the approved gate is the acknowledgement (M5a 10.3)
            verdict = self.deviation_gate(self.state.locked, locked.preregistration, sid)
            if verdict == "approved":
                self.emit(_LOCK, LockPreregistration(revision=self.r, step_id=sid))
            elif verdict == "rejected":
                self.fail(sid, f"lock_deviation:{sid}")

    # --- items 6, 7 and 8 ------------------------------------------------------------------------------------------------

    def start(self) -> list[tuple[str, bool]]:
        """Item 6: take the candidates that fit, ready the rest. Returns the candidates left out, each with whether the budget
        left it out."""
        holds_capacity = {sid for sid in self.attempts if sid not in self.steps or self.steps[sid].kind != "gate"}
        running = Counter(a.resource for step_state in self.state.steps if step_state.step_id in holds_capacity
                          for a in step_state.attempts if a.status == "running")
        total = sum(running.values())
        lengths = self.critical_paths()
        spent = dict.fromkeys(BUDGET_KINDS, Decimal(0))
        taken: list[str] = []
        left: list[tuple[str, bool]] = []
        short: dict[str, tuple[str, ...]] = {}
        taken_class: Counter[str] = Counter()
        for sid in sorted(self.candidates, key=lambda c: (-lengths[c], self.pos[c], c)):
            step = self.steps[sid]
            gate_step = step.kind == "gate"
            fits_capacity = gate_step or (
                running[step.resource] + taken_class[step.resource] + 1 <= self.capacity.per_class[step.resource]
                and total + taken_class.total() + 1 <= self.capacity.max_parallel_steps)
            estimate = _estimate(step)
            exempt = self.answer(f"{self.base}:{sid}:{self.next_attempt(sid)}:budget:ask_owner") == "retry"
            short[sid] = tuple(k for k in BUDGET_KINDS
                               if estimate[k] > 0 and spent[k] + estimate[k] > Decimal(repr(self.state.budget_left[k])))
            fits_budget = exempt or not short[sid]
            if fits_capacity and fits_budget:
                taken.append(sid)
                spent = {k: spent[k] + estimate[k] for k in BUDGET_KINDS}
                if not gate_step:
                    taken_class[step.resource] += 1
            else:
                left.append((sid, not fits_budget))
        for sid in taken:
            self.emit(_START, self.start_action(sid))
        exhausted = total == 0 and not taken_class               # a gate step frees nothing; never the call's final output
        for sid, by_budget in left:
            if exhausted and by_budget:
                self.exhausted(sid, "budget", self.next_attempt(sid), budget=True, kinds=short[sid])
            else:
                self.emit(_READY, ReadyStep(step_id=sid, revision=self.r, attempt=self.next_attempt(sid)))
        return left

    def start_action(self, sid: str) -> StartStep:
        step, key = self.steps[sid], self.key(sid)
        # a retry: the newest attempt in cur(S) that was not drained failed, and its failure decides the oom rule (M3a-D29)
        prior = next((a for a in reversed(self.cur(sid)) if (a.status, a.failure) != ("cancelled", "drained")), None)
        retry = prior is not None and prior.status == "failed"
        return StartStep(step_id=sid, revision=self.r, attempt=self.next_attempt(sid), resource=step.resource, step_key=key.key,
                         inputs=key.inputs, image=step_image(self.plan, step),
                         fresh_context=step.retry.fresh_context if retry else True,
                         larger_profile=retry and prior.failure == "oom" and step.retry.larger_profile_on_oom)

    def critical_paths(self) -> dict[str, int]:
        """The remaining critical-path length of each candidate: the longest sum, in integer milliseconds, of
        round(eta_prior.p50_s * 1000) (0 without a prior) from the step to a sink."""
        dependents: dict[str, list[str]] = {sid: [] for sid in self.ids}
        for sid in self.ids:
            for d in self.deps[sid]:
                if d in dependents:
                    dependents[d].append(sid)
        lengths: dict[str, int] = {}

        def walk(sid: str, trail: set[str]) -> int:
            if sid not in lengths:
                if sid in trail:
                    raise ValueError(f"the plan's dependencies form a cycle through {sid}")
                trail.add(sid)
                prior = self.steps[sid].eta_prior
                own = round(prior.p50_s * 1000) if prior is not None else 0
                lengths[sid] = own + max((walk(t, trail) for t in dependents[sid]), default=0)
                trail.discard(sid)
            return lengths[sid]

        for sid in self.candidates:
            walk(sid, set())
        return lengths

    def report(self) -> None:
        """Item 7 (M5a 10.4): the report gate after critic.grounding is done or skipped. A passing verdict gets the plan's
        auto-approve window; a skipped, degraded or unreadable one, and attention or unreviewed, never auto-approve. A done
        step whose fact is not loaded is a fact hold."""
        if "critic.grounding" not in self.steps or self.status("critic.grounding") not in ("done", "skipped"):
            return
        gid, g, verdict = self.gate(f"{self.base}:_run:report")
        if verdict == "absent":
            timeout_s, prompt = None, "Approve the report"
            last = self.latest("critic.grounding")
            if (self.status("critic.grounding") == "done" and last.status == "succeeded"
                    and self.has_output("critic.grounding", "grounding")):
                if ("critic.grounding", "grounding") not in self.facts:
                    self.waiting = True                          # a fact hold
                    return
                try:
                    found = GroundingVerdict.model_validate(self.facts[("critic.grounding", "grounding")])
                except ValidationError:
                    found = None
                if found is not None:
                    prompt = report_prompt(found)
                    timeout_s = self.plan.policy.report_auto_window_s if found.status == "pass" else None
            self.emit(_OPEN, OpenGate(gate_id=gid, gate_kind="report", step_id=None, revision=self.r, attempt=None, when="run",
                                      default_action="approve", timeout_s=timeout_s, prompt=prompt))
        elif verdict == "open":
            self.hold(g, "approve")

    def terminal(self, left: list[tuple[str, bool]]) -> None:
        """Item 8, only when this call produced nothing but ReadyStep actions and no attempt is live."""
        if any(not isinstance(action, ReadyStep) for _, _, action in self.out):
            return
        if any(a.status in LIVE for step_state in self.state.steps for a in step_state.attempts):
            return
        statuses = [(sid, self.status(sid)) for sid in self.ids]
        report = self.gate(f"{self.base}:_run:report")[2] if "critic.grounding" in self.steps else None
        if all(status in ("done", "skipped") for _, status in statuses) and report in (None, "approved"):
            self.emit(_END, CompleteRun(revision=self.r, status="completed", reason="done"))
            return
        if self.waiting:
            return
        rejected = next((sid for sid, status in statuses if status == "rejected"), None)
        if rejected is not None or report == "rejected":
            self.emit(_END, CompleteRun(revision=self.r, status="cancelled", resumable=False,
                                        reason=f"rejected:{rejected or 'report'}"))
        elif left and not any(by_budget for _, by_budget in left):
            classes = sorted({self.steps[sid].resource for sid, _ in left})
            self.emit(_END, FailRun(revision=self.r, reason="no_capacity:" + ",".join(classes)))
        else:
            stuck = [sid for sid, status in statuses if status not in ("done", "skipped", "rejected")]
            self.emit(_END, FailRun(revision=self.r, reason="stalled:" + ",".join(stuck)))
